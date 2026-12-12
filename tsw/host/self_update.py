"""``tsw host update``: the self-update from a terminal in one command (T367).

DN031 sets the behaviour, CC031 the Claude Code specifics. The user runs it outside
any host session; running it confirms the update. It pulls the product checkout under the same
gate as the ``tsw-update`` skill (clean, on ``main``, the target's CI passed, fast-forward only;
``--allow-ci-failure`` and ``--no-pull`` relax it), continues in a new process from the pulled
code, then does what ``tsw host update-plan`` lists and a terminal can do: rebuild the projection,
rerun ``tsw setup install``, render (with the plugin copy), restart the Dashboard service and
update TaskSteward's auto mode rules in the user settings. It asks only before what affects the
user: changing the auto mode rules, and a rebuild, which means restarting Claude app (M-T367-1).
It records ``maintenance.performed`` (``kind: host_update``, ``via: terminal``) and ``updated`` in
``tsw-home.json``, and lists what only the app or the main session can do.

``--auto`` is the same update run by the Dashboard service after Claude app has closed (DN033,
T398): nobody is asked (``update.auto_on_app_close`` is the user's consent to the rebuild
and the rules), the Dashboard service is left to restart itself, and the records say ``via:
auto``. ``--rollback-from`` marks the run that puts the old version back after a failed one.

Git, ``gh`` and the host's files are the real ones; tests point ``gh`` at a stand-in on ``PATH``
and the product checkout at a temporary repository (``repo``).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from tsw.commands import Command
from tsw.config import DEFAULTS, load_config
from tsw.errors import TswError, rejected
from tsw.events import EventDraft, utc_now
from tsw.home import Home, read_marker, record_render, record_update
from tsw.host import dashboard_service, release_notes, update_plan, workdeck_sync
from tsw.host.version import REPO_ROOT, commit_of, git, render_record
from tsw.ledger import Ledger
from tsw.plugins import registry
from tsw.plugins.api import HostIntegration
from tsw.plugins.words import w
from tsw.storage.fs import FsStorage
from tsw.winproc import no_window

MAIN_BRANCH = "main"
REMOTE = "origin"
GH_TIMEOUT_SECONDS = 60
# A run concluded like this does not stop the update; at least one must have succeeded.
CI_PASSING = frozenset({"success", "skipped"})
EVENT = "maintenance.performed"
# What a terminal cannot do: the session-side actions of the plan (DN031 step 4).
SESSION_ACTIONS = ("reread_skills", "reload", "instructions")
TELL_MAIN_SESSION = (
    "在主会话中说一句（例如“已在终端更新 tsw”），主会话按 tsw-update skill 验证并记录"
)

# ``ask(prompt, default)``: the user's yes or no, or None when nobody can answer (no terminal).
Ask = Callable[[str, bool], "bool | None"]
Say = Callable[[str], None]


def _quiet(line: str) -> None:
    del line


# ---------------------------------------------------------------------- pulling


def remote_slug(url: str) -> tuple[str, str, str] | None:
    """``(host, owner, name)`` of a git remote URL (https, ssh or scp-like), or None."""
    match = re.match(
        r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)(?::\d+)?[/:]([^/]+)/([^/]+?)(?:\.git)?/?$",
        url.strip(),
    )
    return (match.group(1).lower(), match.group(2), match.group(3)) if match else None


def gh_command(env: Mapping[str, str]) -> str | None:
    return shutil.which("gh", path=env.get("PATH"))


def _run(command: Sequence[str], env: Mapping[str, str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(env),
            timeout=GH_TIMEOUT_SECONDS,
            creationflags=no_window(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def choose_account(
    gh: str, env: Mapping[str, str], host: str, owner: str, wanted: str | None
) -> str | None:
    """The account to read the CI with when it is not gh's active one (``gh-account`` §1):
    ``wanted``, else a signed-in account named like the repository's owner; None for the active
    account."""
    if wanted:
        return wanted
    code, out, _ = _run([gh, "auth", "status", "--hostname", host, "--json", "hosts"], env)
    if code != 0:
        return None
    try:
        data: Any = json.loads(out)
    except ValueError:
        return None
    hosts: Any = cast("dict[str, Any]", data).get("hosts") if isinstance(data, dict) else None
    found: Any = cast("dict[str, Any]", hosts).get(host) if isinstance(hosts, dict) else None
    for entry in cast("list[Any]", found) if isinstance(found, list) else []:
        if not isinstance(entry, dict):
            continue
        item = cast("dict[str, Any]", entry)
        login = str(item.get("login") or "")
        if login.lower() == owner.lower() and item.get("state") in (None, "success"):
            return None if item.get("active") else login
    return None


def account_env(gh: str, env: Mapping[str, str], host: str, account: str | None) -> dict[str, str]:
    """``env`` for one gh command as ``account`` (``gh-account`` §3 A): the token only goes into
    the child's environment; a failure gives a token that fails rather than the active account."""
    out = dict(env)
    if account is None:
        return out
    code, token, _ = _run([gh, "auth", "token", "--hostname", host, "--user", account], env)
    value = token.strip() if code == 0 and token.strip() else "none"
    key = "GH_TOKEN" if host == "github.com" or host.endswith(".ghe.com") else "GH_ENTERPRISE_TOKEN"
    out[key] = value
    return out


def ci_state(
    repo: Path, env: Mapping[str, str], commit: str, gh_user: str | None = None
) -> dict[str, Any]:
    """The CI of ``commit`` on the product repository's host: ``ok`` when there is at least one
    run, every run has completed and each concluded ``success`` or ``skipped`` (one succeeded)."""
    # The configured URL, not ``remote get-url``: that one applies ``insteadOf`` rewrites.
    url = (git(repo, "config", "--get", f"remote.{REMOTE}.url") or "").strip()
    slug = remote_slug(url)
    if slug is None:
        return {"ok": False, "conclusion": "unknown", "error": "读不出 origin 的托管位置"}
    host, owner, name = slug
    repository = f"{host}/{owner}/{name}"
    gh = gh_command(env)
    if gh is None:
        return {
            "ok": False,
            "conclusion": "unknown",
            "repository": repository,
            "error": "找不到 gh 命令",
        }
    account = choose_account(gh, env, host, owner, gh_user)
    code, out, err = _run(
        [
            gh,
            "run",
            "list",
            "--commit",
            commit,
            "-R",
            repository,
            "--json",
            "name,status,conclusion,url",
        ],
        account_env(gh, env, host, account),
    )
    state: dict[str, Any] = {"repository": repository}
    if code != 0:
        tail = [line for line in err.splitlines() if line.strip()][-3:]
        return {**state, "ok": False, "conclusion": "unknown", "error": " ".join(tail) or "gh 失败"}
    try:
        found: Any = json.loads(out or "[]")
    except ValueError:
        return {**state, "ok": False, "conclusion": "unknown", "error": "gh 的输出不是 JSON"}
    runs = [cast("dict[str, Any]", r) for r in cast("list[Any]", found) if isinstance(r, dict)]
    state["runs"] = [{k: r.get(k) for k in ("name", "status", "conclusion", "url")} for r in runs]
    if not runs:
        conclusion = "none"
    elif any(r.get("status") != "completed" for r in runs):
        conclusion = "in_progress"
    elif all(r.get("conclusion") in CI_PASSING for r in runs) and any(
        r.get("conclusion") == "success" for r in runs
    ):
        conclusion = "success"
    else:
        conclusion = "failure"
    return {**state, "ok": conclusion == "success", "conclusion": conclusion}


CI_WORDS = {
    "none": "目标提交在主分支上还没有 CI 运行",
    "in_progress": "目标提交的 CI 仍在运行：等它结束后再运行",
    "failure": "目标提交的 CI 没有通过",
    "unknown": "读不到目标提交的 CI 结论",
}


def pull(
    repo: Path,
    env: Mapping[str, str],
    *,
    allow_ci_failure: bool = False,
    gh_user: str | None = None,
    before_merge: Callable[[str], None] | None = None,
    say: Say = _quiet,
) -> dict[str, Any]:
    """Fast-forward the product checkout to ``origin/main`` under the CI gate (DN031
    step 1). Stops (raises) before changing anything when a check fails; ``before_merge(target)``
    runs last before the merge and may stop it too."""
    status = git(repo, "status", "--porcelain", "--untracked-files=no")
    if status is None:
        raise rejected("读不到产品检出的 git 状态", reason="git_failed", repo=str(repo))
    if status.strip():
        raise rejected(
            "产品检出有本地改动，没有拉取：提交或撤销后再运行；要用检出的现状更新时加 --no-pull",
            reason="checkout_dirty",
            repo=str(repo),
            changes=status.splitlines()[:10],
        )
    branch = (git(repo, "branch", "--show-current") or "").strip()
    if branch != MAIN_BRANCH:
        raise rejected(
            f"产品检出不在 {MAIN_BRANCH} 分支（当前 {branch or '分离的 HEAD'}），没有拉取；"
            "要用检出的现状更新时加 --no-pull",
            reason="not_on_main",
            branch=branch,
        )
    say(f"拉取：git fetch {REMOTE}")
    if git(repo, "fetch", REMOTE) is None:
        raise rejected(f"git fetch {REMOTE} 失败", reason="fetch_failed")
    before = commit_of(repo, "HEAD")
    target = commit_of(repo, f"{REMOTE}/{MAIN_BRANCH}")
    if before is None or target is None:
        raise rejected("找不到 HEAD 或目标提交", reason="git_failed")
    if target == before:
        say(f"已是 {REMOTE}/{MAIN_BRANCH}（{target[:12]}），不用拉取")
        return {"pulled": False, "from": before, "to": target}
    if git(repo, "merge-base", "--is-ancestor", "HEAD", f"{REMOTE}/{MAIN_BRANCH}") is None:
        raise rejected(
            f"不能快进到 {REMOTE}/{MAIN_BRANCH}：产品检出有不在主分支上的提交",
            reason="not_fast_forward",
        )
    ci = ci_state(repo, env, target, gh_user)
    if ci["ok"]:
        say(f"CI：{target[:12]} 已通过（{ci.get('repository')}）")
    elif allow_ci_failure:
        say(
            f"CI：{CI_WORDS.get(str(ci['conclusion']), ci['conclusion'])}；--allow-ci-failure，继续"
        )
    else:
        hint = "可用 --gh-user 指定读 CI 的账号；" if ci["conclusion"] == "unknown" else ""
        raise rejected(
            f"{CI_WORDS.get(str(ci['conclusion']), 'CI 没有通过')}，没有拉取。{hint}"
            "确定要更新到它时加 --allow-ci-failure",
            reason="ci_not_passed",
            ci=ci,
        )
    if before_merge is not None:
        before_merge(target)
    # The commit whose CI was read, not the remote branch: a fetch meanwhile (the main session's
    # new-version check, DN030 §3.2) may have moved it on to an unchecked commit (PR #137).
    if git(repo, "merge", "--ff-only", target) is None:
        raise rejected("git merge --ff-only 失败，检出没有改变", reason="merge_failed")
    say(f"已快进：{before[:12]} → {target[:12]}")
    return {"pulled": True, "from": before, "to": target, "ci": ci}


def rerun_command(home: Path, forwarded: Sequence[str]) -> list[str]:
    """The pulled version runs the rest (DN030 §1 principle 1): ``python -m tsw`` in the
    checkout imports the checkout's ``tsw`` first."""
    return [
        sys.executable,
        "-m",
        "tsw",
        "--home",
        str(home),
        "host",
        "update",
        "--no-pull",
        *forwarded,
    ]


def rerun(repo: Path, env: Mapping[str, str], command: Sequence[str]) -> int:
    """The pulled version in this process's console, with this process's input and output (the
    terminal's prompts and result, or the files the Dashboard service reads): never a console of
    its own, where they would be lost. This process always has one: a terminal, or the hidden
    console of the service's child (CC033)."""
    return subprocess.run(
        list(command), cwd=str(repo), env=dict(env), creationflags=0, check=False
    ).returncode


# ---------------------------------------------------------------------- the update


@dataclass
class Options:
    yes: bool = False
    rules: bool = True
    # Run by the Dashboard service on closing Claude app (DN033): implies ``yes``, keeps
    # the hosted service running (it restarts itself), records ``via: auto``.
    auto: bool = False
    # The target of a failed automatic update this run undoes (``--rollback-from``).
    rollback_from: str | None = None
    running: Sequence[str] = ()
    restart_confirmed: bool = False
    # What the first process pulled: ``{"from", "to", "ci"}`` (``--pulled-from`` / ``--pulled-ci``).
    pulled: Mapping[str, Any] | None = None
    notes: list[str] = field(default_factory=list[str])


def restart_prompt() -> str:
    return (
        f"这次更新要重建账本投影：重建之后到重启 {w('app')} 之前，各会话都写不了账本，"
        f"所以要重启 {w('app')}（会打断各会话正在进行的一轮）。继续更新"
    )


def confirm_restart(ask: Ask, *, yes: bool) -> None:
    """The one confirmation a rebuild needs: restarting Claude app (M-T367-1)."""
    if yes:
        return
    answer = ask(f"{restart_prompt()}？", True)
    if answer is None:
        raise rejected(
            f"这次更新要重建账本投影并重启 {w('app')}，非交互运行没有人确认：加 --yes 再运行，"
            "什么都没有改",
            reason="not_confirmed",
        )
    if not answer:
        raise rejected(f"没有确认重启 {w('app')}，什么都没有改", reason="not_confirmed")


def needs_rebuild(plan: Mapping[str, Any]) -> bool:
    return "ledger_rebuild" in cast("list[Any]", plan.get("pending") or [])


def _rule_names(action: Mapping[str, Any]) -> list[str]:
    return [
        str(cast("dict[str, Any]", r).get("rule"))
        for r in cast("list[Any]", action.get("rules") or [])
        if isinstance(r, dict)
    ]


def restart_step() -> str:
    return f"完全退出并重新打开 {w('app')}（新的 tsw 运行时与插件在重新打开后才生效）"


def hooks_notice_step() -> str:
    return (
        "hooks 配置（~/.copilot/hooks/task-steward.json）已更新：新建会话自动生效；"
        "/mcp reload 不重载已有会话的 hooks，已有运行中会话若需立即使用新 hooks "
        f"请重启会话或 {w('app')}，否则可不打断"
    )


def reload_mcp_step(*, hooks_changed: bool = False) -> str:
    base = (
        "在主会话输入框输入 /mcp reload 原地重载 tsw MCP server"
        "（不中断运行中的 worker 与例行会话，也不丢失主会话上下文）"
    )
    return f"{base}；{hooks_notice_step()}" if hooks_changed else base


def rebuilt_step() -> str:
    return (
        f"完全退出并重新打开 {w('app')}（账本投影已重建：旧的 tsw MCP 读不了新投影，重新打开后各"
        "会话"
        "才能继续写入）"
    )


def _session_steps(actions: Mapping[str, Mapping[str, Any]], *, rebuilt: bool) -> list[str]:
    """What only the app or the main session can do, in the plan's terms (CC031, CP030). After a
    rebuild the app restarts whatever ``update.reload`` says (T367 r1 F3)."""
    steps: list[str] = [rebuilt_step()] if rebuilt else []
    reload = actions.get("reload")
    instructions = actions.get("instructions")
    for action in (reload, instructions):
        if action is None or not (action.get("pending") or action.get("manual")):
            continue
        mode = action.get("mode")
        if rebuilt and mode in ("restart_host", "new_session", "reload_mcp", "compact", "clear"):
            continue  # the restart above reloads every session and its instructions
        if mode == "restart_host":
            if restart_step() not in steps:
                steps.append(restart_step())
        elif mode == "reload_mcp":
            steps.append(reload_mcp_step(hooks_changed=bool(action.get("hooks_changed"))))
        elif mode == "new_session":
            steps.append("在主会话中说“已在终端更新 tsw”，主会话创建接班主会话并让出调度租约")
        elif mode == "compact":
            steps.append("在主会话输入 /compact，重新载入新的主会话说明")
        elif mode == "clear":
            steps.append("主会话记账后清空自己的上下文（在主会话中说一句即可）")
    if not rebuilt and "hooks_notice" in actions:
        steps.append(hooks_notice_step())
    skills = actions.get("reread_skills")
    if skills is not None:
        names = "、".join(str(s) for s in cast("list[Any]", skills.get("skills") or []))
        steps.append(f"主会话重读已调用过的 skill（{names}）")
    return steps


def _render(home: Home, env: Mapping[str, str], repo: Path) -> dict[str, Any]:
    """What ``tsw host render`` does (DN012 §2, DN030 §2)."""
    host = _host(home)
    with FsStorage(home).writer():
        written = host.render_instructions(home)
        record_render(home, render_record(repo))
    return {"written": len(written), "plugin": host.update_plugin(env)}


def _host(home: Home) -> HostIntegration:
    """The data directory's host (DN049 §3.7)."""
    return registry.configured_host(load_config(home))


def _render_current(home: Home, env: Mapping[str, str], target: str, *, dirty: bool) -> bool:
    """Rendered at ``target`` from a clean checkout and the plugin copies current. A checkout
    with uncommitted changes (``--no-pull`` on a local build) always renders again, and so does
    the next run after one (T367 r1 F2)."""
    if dirty:
        return False
    rendered: Any = read_marker(home.root).get("rendered")
    found = cast("dict[str, Any]", rendered) if isinstance(rendered, dict) else {}
    copies = _host(home).installed_copies(env)
    return (
        found.get("commit") == target
        and not found.get("dirty")
        and all(c.get("current") for c in copies)
    )


def _setup_install(env: Mapping[str, str], *, rules: bool = True) -> dict[str, Any]:
    """``tsw setup install`` with the saved answers (DN009 §10); without ``rules`` (``--no-rules``)
    it leaves the user settings alone this time."""
    from tsw.setup import steps as setup_steps  # noqa: PLC0415  (only on an install machine)
    from tsw.setup.record import answers_path  # noqa: PLC0415

    if not answers_path(env).is_file():
        raise rejected(
            "没有保存的安装答案：请在终端运行 tsw setup install --interactive",
            reason="invalid_input",
        )
    # The saved answers as the installer loads them (an older file's answers migrated, T367 r2
    # F6); --no-rules then only changes this run's choice, not the saved file.
    ctx = setup_steps.context(env, require_answers=True)
    if ctx.problems:
        raise rejected("安装答案有问题", reason="setup_preconditions", problems=ctx.problems)
    if not rules:
        ctx.answers["user_settings"] = False
    return setup_steps.install(ctx, open_browser=False)


def _port(home: Home) -> int:
    config = load_config(home)
    if not config.valid:
        return int(DEFAULTS["dashboard"]["port"])
    return int(config.get("dashboard.port"))


def run(
    home: Home,
    ledger: Ledger,
    *,
    env: Mapping[str, str],
    options: Options,
    ask: Ask,
    say: Say = _quiet,
    repo: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Steps 3–6 of DN031 on the checkout as it is (after the pull, or ``--no-pull``)."""
    if options.auto:
        options = replace(options, yes=True)
    options = replace(options, running=_running(home, options))
    plan = _plan(home, ledger, env, options, repo)
    target = str(plan["to"])
    actions = {str(a["action"]): a for a in cast("list[dict[str, Any]]", plan["actions"])}
    pending = set(cast("list[str]", plan["pending"]))
    notes = list(options.notes)
    # Tracked changes only, as the pull and the render record count them: an untracked file (a
    # stray ``NUL`` on Windows, ``__pycache__``) is no local build (T367 live run).
    dirty = (git(repo, "status", "--porcelain", "--untracked-files=no") or "").strip()
    if dirty:
        notes.append(
            "产品检出有未提交的改动：render 按工作区生成，改动的分类只按提交计算；"
            f"未提交的改动改了运行时代码时，请自己决定是否重启 {w('app')}"
        )
    say(
        f"更新：{str(plan['from'])[:12]} → {target[:12]}；类别 "
        f"{'、'.join(plan['categories']) or '无'}；待做 {'、'.join(sorted(pending)) or '无'}"
    )

    # Everything that needs the user is asked here, before any change (M-T367-1).
    rebuild = needs_rebuild(plan)
    if rebuild and not options.restart_confirmed:
        confirm_restart(ask, yes=options.yes)
    setup = cast("Mapping[str, Any]", plan["state"].get("setup") or {})
    by_setup = bool(setup.get("installed")) or setup.get("status") == "installing"
    setup_managed = by_setup and bool(setup.get("user_settings"))
    rules = actions.get("host_rules")
    steps: list[str] = []
    apply_rules = False
    readable = rules is None or rules.get("readable") is not False
    if rules is not None and not readable:
        steps.append(str(rules["how"]))  # an unreadable settings.json: the user fixes it first
    elif rules is not None and setup_managed and not options.rules:
        steps.append(
            f"更新用户设置中的 auto 模式规则（{'、'.join(_rule_names(rules))}）："
            "不加 --no-rules 运行 tsw host update"
        )
    elif rules is not None and not setup_managed:
        names = "、".join(_rule_names(rules))
        settings = _host(home).setup_steps().settings_path(env)
        if not options.rules:
            steps.append(
                f"更新用户设置中的 auto 模式规则（{names}）：不加 --no-rules 运行 tsw host update"
            )
        elif options.yes:
            apply_rules = True
        else:
            answer = ask(
                f"更新 {settings} 中 TaskSteward 的 auto 模式规则（{names}）？"
                "先备份，只按规则名替换这些规则，其他内容不动",
                True,
            )
            apply_rules = bool(answer)
            if not apply_rules:
                why = "非交互运行时加 --yes" if answer is None else "需要时"
                steps.append(
                    f"更新用户设置中的 auto 模式规则（{names}）：{why}再运行 tsw host update"
                )

    done: list[str] = []
    failed: list[str] = []
    results: dict[str, Any] = {}

    def attempt(name: str, action: Callable[[], dict[str, Any]], step: str) -> bool:
        say(f"· {name}")
        try:
            results[name] = action()
        except (TswError, OSError) as exc:
            message = exc.message if isinstance(exc, TswError) else str(exc)
            details = exc.details if isinstance(exc, TswError) else {}
            results[name] = {"error": message, **details}
            failed.append(name)
            steps.append(f"{step}（终端中失败：{message}）")
            say(f"  失败：{message}")
            return False
        if results[name].get("ok") is False:  # ran, but its own check failed (setup's verify)
            failed.append(name)
            steps.append(f"{step}（结果未通过核对，见输出中的 results.{name}）")
            say("  未通过核对")
            return False
        done.append(name)
        return True

    if rebuild:

        def rebuild_projection() -> dict[str, Any]:
            report = ledger.audit()
            if not report.get("ok"):
                raise rejected("账本审计有问题，没有重建投影", reason="audit_failed", audit=report)
            return {"projected_seq": ledger.rebuild().sequence}

        if not attempt("ledger_rebuild", rebuild_projection, "重建账本投影：tsw ledger rebuild"):
            # The rest needs a readable projection: stop here and say so.
            return _finish(
                home,
                ledger,
                env,
                options=options,
                repo=repo,
                plan=plan,
                outcome=_Outcome(done, failed, steps, notes, results),
                say=say,
            )

    # The install script keeps the rules on a machine it maintains (DN009 §7); --no-rules keeps
    # it from touching the user settings there too (T367 r1 F1).
    rules_by_setup = rules is not None and readable and setup_managed and options.rules
    if "reinstall" in actions or rules_by_setup:
        if by_setup:
            ran = attempt(
                "reinstall",
                lambda: _setup_install(env, rules=options.rules),
                "重新运行 tsw setup install",
            )
            if ran and rules_by_setup:
                done.append("host_rules")
        elif "reinstall" in actions:
            steps.append(str(actions["reinstall"]["how"]))

    # Undoing a failed automatic update always renders again: the new version's render may have
    # stopped part way, before it moved its record (review r1, Copilot).
    if options.rollback_from or not _render_current(home, env, target, dirty=bool(dirty)):
        attempt("render", lambda: _render(home, env, repo), "在终端运行 tsw host render")
        report: Any = cast("dict[str, Any]", results.get("render") or {}).get("plugin")
        follow: Any = (
            cast("dict[str, Any]", report).get("next") if isinstance(report, dict) else None
        )
        if follow:
            steps.append(f"插件副本：{follow}")

    dashboard = actions.get("dashboard_restart")
    if (
        dashboard is not None
        and dashboard.get("pending")
        and attempt(
            "dashboard_restart",
            # The automatic update leaves the hosted service alone: it ends itself afterwards
            # and Task Scheduler starts it on the new code (CC033).
            lambda: (
                workdeck_sync.restart_deck(home, env)
                if options.auto
                else workdeck_sync.restart_all(home, env, _port(home))
            ),
            "在终端运行 tsw dashboard restart",
        )
    ):
        # A workdeck too old to restart one plugin (DN032 T5): the user's step.
        deck = cast("dict[str, Any]", results["dashboard_restart"].get("workdeck") or {})
        if deck.get("user_step"):
            steps.append(str(deck["user_step"]))

    if apply_rules:
        backups = dashboard_service.state_dir(env) / "backups"
        attempt(
            "host_rules",
            lambda: (
                _host(home)
                .setup_steps()
                .apply_user_settings(env, {}, _host(home).auto_mode_rules(), backups)
            ),
            "更新用户设置中的 auto 模式规则：修正 settings.json 后再运行 tsw host update",
        )

    steps += _session_steps(actions, rebuilt="ledger_rebuild" in done)
    return _finish(
        home,
        ledger,
        env,
        options=options,
        repo=repo,
        plan=plan,
        outcome=_Outcome(done, failed, steps, notes, results),
        say=say,
    )


def _running(home: Home, options: Options) -> list[str]:
    """The running versions to plan from: the given ones, and the start of an earlier terminal
    update the main session has not verified yet. Its session steps (a restart, ``/compact``)
    may not have happened, and the render has moved its record on (PR #98 review)."""
    running = [str(c) for c in options.running]
    last: Any = read_marker(home.root).get("updated")
    if isinstance(last, dict):
        earlier = cast("dict[str, Any]", last)
        start = earlier.get("from")
        if not earlier.get("verified") and isinstance(start, str) and start not in running:
            running.append(start)
    return running


def _plan(
    home: Home, ledger: Ledger, env: Mapping[str, str], options: Options, repo: Path
) -> dict[str, Any]:
    try:
        return update_plan.current(home, ledger, env=env, running=options.running, repo=repo)
    except TswError as exc:
        if exc.details.get("reason") != "from_unknown":
            raise
    # No render record and no running commit (a data directory never rendered): plan from the
    # target itself, so only what the state shows is done (render, Dashboard, rules).
    return update_plan.current(home, ledger, env=env, start="HEAD", running=(), repo=repo)


@dataclass
class _Outcome:
    """What one run did: the actions done and failed, the user's remaining steps, notes and each
    action's result."""

    done: list[str]
    failed: list[str]
    steps: list[str]
    notes: list[str]
    results: dict[str, Any]


def _finish(
    home: Home,
    ledger: Ledger,
    env: Mapping[str, str],
    *,
    options: Options,
    repo: Path,
    plan: Mapping[str, Any],
    outcome: _Outcome,
    say: Say,
) -> dict[str, Any]:
    """Verify with a new plan, record, and list what is left (DN031 steps 5–6)."""
    done, failed, notes, results = outcome.done, outcome.failed, outcome.notes, outcome.results
    steps = outcome.steps
    # A failure of an earlier run that this run did not get to stays recorded (T367 r2 F7).
    last = cast("Mapping[str, Any]", plan["state"].get("last_update") or {})
    earlier = [str(a) for a in cast("list[Any]", last.get("failed") or [])]
    still = set(cast("list[Any]", plan.get("pending") or []))
    failed = [*failed, *(a for a in earlier if a in still and a not in done and a not in failed)]
    # From the same start: the render just moved its record to the target, and what the sessions
    # loaded is as old as before (a reload stays pending until the app restarts).
    if options.running:
        after = update_plan.current(home, ledger, env=env, running=options.running, repo=repo)
    else:
        after = update_plan.current(
            home, ledger, env=env, start=str(plan["from"]), running=(), repo=repo
        )
    left = [str(p) for p in cast("list[Any]", after["pending"])]
    # What the main session still confirms: manual session actions of the plan this run acted
    # on (a re-plan from the moved render record may no longer show them, review r5 F10), and
    # those still pending after it.
    session_left = sorted(
        {
            str(a["action"])
            for a in cast("list[dict[str, Any]]", plan["actions"])
            if a["action"] in SESSION_ACTIONS and a.get("manual")
        }
        | {
            str(a["action"])
            for a in cast("list[dict[str, Any]]", after["actions"])
            if a["action"] in SESSION_ACTIONS and (a.get("pending") or a.get("manual"))
        }
    )
    if options.auto and "dashboard_restart" in left and "dashboard_restart" not in failed:
        # The hosted Dashboard service runs this update and still serves the old code: it ends
        # itself after this process and Task Scheduler starts it on the new one (CC033;
        # review r1 F4). Only a workdeck entry still behind is left to do.
        behind = [
            a
            for a in cast("list[dict[str, Any]]", after["actions"])
            if a["action"] == "dashboard_restart" and a.get("workdeck")
        ]
        if not behind:
            left.remove("dashboard_restart")
            notes.append("Dashboard 服务在本次更新结束后自己重启，由计划任务用新代码启动")
    unexpected = [p for p in left if p not in ("reload", "instructions")]
    if unexpected and not failed:
        notes.append(f"更新后仍待做：{'、'.join(unexpected)}（见 tsw host update-plan）")
    steps = [*steps, TELL_MAIN_SESSION]
    pulled = options.pulled or {}
    data: dict[str, Any] = {
        "kind": "host_update",
        "via": _via(options),
        # The earliest start not yet verified, which may be older than this pull's (review r4 F9;
        # the pull itself is under ``pulled``).
        "from": str(plan["from"]),
        "to": str(plan["to"]),
        "categories": list(cast("Mapping[str, Any]", plan["categories"])),
        "actions": done,
        "pending": left,
        "user_steps": steps,
        # Session actions nothing can check (/compact, re-reading skills) wait for the main
        # session's update_record (review r4 F8).
        "verified": not left and not failed and not session_left,
    }
    if pulled:
        data["pulled"] = {k: pulled.get(k) for k in ("from", "to", "ci") if pulled.get(k)}
    if options.rollback_from:
        data["rolled_back"] = {"from": options.rollback_from, "to": str(plan["to"])}
        notes.insert(0, f"退回：{options.rollback_from[:12]} 上的自动更新失败，恢复原来的版本")
    if failed:
        data["failed"] = failed
    if notes:
        data["notes"] = "；".join(notes)
    try:
        sequence = _record(ledger, data, channel="user-auto" if options.auto else "user-cli")
    except TswError as exc:
        # The projection cannot be read (a rebuild that failed): the terminal output is all.
        # Any other refusal (a quiesced data directory, say) stops here, unrecorded.
        if exc.details.get("reason") != "rebuild_required":
            raise
        sequence = None
        data["notes"] = "；".join([*notes, f"没有记入账本：{exc.message}"])
    record_update(
        home,
        {
            "sequence": sequence,
            "at": utc_now(),
            "via": _via(options),
            "from": data["from"],
            "to": data["to"],
            "actions": done,
            "pending": left,
            "failed": failed,
            "user_steps": steps,
            "verified": data["verified"],
        },
    )
    out: dict[str, Any] = {**data, "sequence": sequence, "results": results}
    # What this update brings the user (DN030 §3.1, T400): shown, not recorded in the ledger.
    out["release_notes"] = list(cast("list[Any]", plan.get("release_notes") or []))
    if failed or unexpected:
        out["ok"] = False
    config = load_config(home)
    tag = config.get("control.language") if config.valid else ""
    for line in summary(out, release_notes.language_key(str(tag or "zh"))):
        say(line)
    return out


def _via(options: Options) -> str:
    return "auto" if options.auto else "terminal"


def _record(ledger: Ledger, data: Mapping[str, Any], *, channel: str = "user-cli") -> int | None:
    """``maintenance.performed`` by the user in a terminal, or for the user by the Dashboard
    service on closing Claude app (``user-auto``, under the user's ``update.auto_on_app_close``).
    No lease: the user's own record, like ``tsw ledger rebuild`` run there."""
    from tsw.direct import principal  # noqa: PLC0415

    actor = {"role": "user", "channel": channel, "principal": principal()}
    result = ledger.commit(
        Command(
            actor=actor,
            input=dict(data),
            build=lambda ctx: [EventDraft(type=EVENT, data=dict(data))],
        )
    )
    return result.last_sequence


def summary(result: Mapping[str, Any], language: str = "zh") -> list[str]:
    """The closing lines a user reads in the terminal."""
    done = "、".join(result.get("actions") or []) or "无"
    lines = [
        f"已更新到 {str(result.get('to'))[:12]}；已做：{done}（账本序号 {result.get('sequence')}）"
    ]
    if result.get("failed"):
        lines.append(f"失败：{'、'.join(result['failed'])}")
    if result.get("notes"):
        lines.append(f"注意：{result['notes']}")
    notes = cast("list[dict[str, Any]]", result.get("release_notes") or [])
    if notes:
        lines.append("这次更新带来（新的在前）：")
        lines += [f"  - {line}" for line in release_notes.lines(notes, language)]
    lines.append("接下来：")
    lines += [f"  {n}. {s}" for n, s in enumerate(result.get("user_steps") or [], 1)]
    return lines


# The reference host's texts under their old names, for code that imported them; made when
# asked for, in the current host's words (DN049 §3.6), never when the module is imported.
_LAZY = {
    "RESTART_PROMPT": restart_prompt,
    "RESTART_STEP": restart_step,
    "REBUILT_STEP": rebuilt_step,
}


def __getattr__(name: str) -> str:
    if name in _LAZY:
        return _LAZY[name]()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
