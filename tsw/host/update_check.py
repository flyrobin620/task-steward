"""``tsw host update-check``: is there a newer product version to tell the user about (DN030
§3.2, CC030 §3; T400)?

Fetches ``origin`` (the checkout and the ledger are not changed), takes ``origin/main`` as the
target and compares it with the installed version: the oldest of the main session's runtime
(``--running``) and the commit ``host render`` recorded. A newer target whose CI passed (the same
gate as ``tsw host update``, DN031 step 1) is ``available``; the release notes it brings
(:mod:`tsw.host.release_notes`) decide whether the main session tells the user.

Read-only and command-line only: the main session's MCP server runs it as a child process
(:mod:`tsw.host.update_notice`) and keeps the outcome, so this module, the CI reading in
:mod:`tsw.host.self_update` and the Dashboard service's state are never imported there.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.events import utc_now
from tsw.home import Home, read_marker
from tsw.host import auto_update, dashboard_service, release_notes
from tsw.host.self_update import MAIN_BRANCH, REMOTE, ci_state
from tsw.host.version import REPO_ROOT, commit_of, git
from tsw.plugins.words import w

# How the user finishes the update (DN030 §3.2): closing Claude app updates it (DN033), or the
# user asks the main session (``tsw-update`` skill) or runs ``tsw host update`` in a terminal.
RESTART_APP = "restart_app"
ASK_UPDATE = "ask_update"
# A CI that has not concluded, or failed, tells nothing yet; the main session tries again later.
CI_OUTCOMES = {
    "success": "available",
    "in_progress": "ci_pending",
    "none": "ci_pending",
    "failure": "ci_failed",
    "unknown": "error",
}


def installed_base(
    home: Home, running: Sequence[str], repo: Path = REPO_ROOT
) -> tuple[str | None, list[dict[str, str]]]:
    """The installed version: the oldest of the given runtime commits and the render record
    (DN030 §1 principle 3); the checkout's ``HEAD`` without either."""
    sources: list[dict[str, str]] = []
    for commit in running:
        resolved = commit_of(repo, commit) if commit.strip() else None
        if resolved:
            sources.append({"source": "running", "commit": resolved})
    rendered: Any = read_marker(home.root).get("rendered")
    recorded: Any = (
        cast("dict[str, Any]", rendered).get("commit") if isinstance(rendered, dict) else None
    )
    if isinstance(recorded, str) and commit_of(repo, recorded):
        sources.append({"source": "rendered", "commit": str(commit_of(repo, recorded))})
    if not sources:
        head = commit_of(repo, "HEAD")
        return head, [{"source": "head", "commit": head}] if head else []
    commits = [s["commit"] for s in sources]
    if len(set(commits)) == 1:
        return commits[0], sources
    oldest = git(repo, "merge-base", "--octopus", *commits)
    return (oldest.strip() if oldest else commits[0]), sources


def how(home: Home, env: Mapping[str, str]) -> str:
    """``restart_app`` when closing Claude app updates tsw (DN033: switched on, Windows, the
    Dashboard service's task registered with the current definition), otherwise ``ask_update``."""
    if os.name != "nt" or not auto_update.enabled(home):
        return ASK_UPDATE
    # The watcher skips an update while the task is not the current definition (DN033, CC033):
    # registered is not enough (PR #137).
    try:
        current = dashboard_service.task_current(env, dashboard_service.home_key(home))
    except OSError:
        current = None
    return RESTART_APP if current is True else ASK_UPDATE


def check(
    home: Home,
    env: Mapping[str, str],
    *,
    running: Sequence[str] = (),
    gh_user: str | None = None,
    repo: Path = REPO_ROOT,
) -> dict[str, Any]:
    """One check (DN030 §3.2): ``outcome`` is ``current``, ``available``, ``ci_pending``,
    ``ci_failed`` or ``error``; ``notes`` are the release notes not installed yet."""
    result: dict[str, Any] = {"checked_at": utc_now()}
    base, sources = installed_base(home, running, repo)
    result.update({"base": base, "base_sources": sources})
    if git(repo, "fetch", "--quiet", REMOTE) is None:
        return {**result, "outcome": "error", "error": f"git fetch {REMOTE} 失败"}
    target = commit_of(repo, f"{REMOTE}/{MAIN_BRANCH}")
    if base is None or target is None:
        return {**result, "outcome": "error", "error": "找不到已安装的版本或目标提交"}
    result["target"] = target
    result["target_date"] = (git(repo, "log", "-1", "--format=%cs", target) or "").strip() or None
    if target == base or git(repo, "merge-base", "--is-ancestor", target, base) is not None:
        return {**result, "outcome": "current", "notes": []}
    count = git(repo, "rev-list", "--count", f"{base}..{target}")
    result["commits"] = int(count.strip()) if count and count.strip().isdigit() else None
    result["notes"] = release_notes.between(base, target, repo)
    ci = ci_state(repo, env, target, gh_user)
    runs = [cast("dict[str, Any]", r) for r in cast("list[Any]", ci.get("runs") or [])]
    urls = [str(r["url"]) for r in runs if r.get("url")]
    result["ci"] = {
        "conclusion": ci.get("conclusion"),
        **({"url": urls[0]} if urls else {}),
        **({"error": ci["error"]} if ci.get("error") else {}),
    }
    result["outcome"] = CI_OUTCOMES.get(str(ci.get("conclusion")), "error")
    if result["outcome"] == "available":
        result["how"] = how(home, env)
    return result


def _error(result: Mapping[str, Any]) -> str:
    ci: Any = result.get("ci") or {}
    return str(result.get("error") or ci.get("error") or "未知")


def summary(result: Mapping[str, Any], language: str) -> list[str]:
    """What ``tsw host update-check`` prints for a person."""
    outcome = result.get("outcome")
    target = str(result.get("target") or "")[:12]
    base = str(result.get("base") or "")[:12]
    notes = list(result.get("notes") or [])
    head = {
        "current": f"已是最新：已安装 {base}，origin/main 为 {target}",
        "available": f"可以更新：{base} → {target}（{result.get('target_date')}，CI 已通过）",
        "ci_pending": f"有新提交 {target}，CI 还没有结论：稍后再查",
        "ci_failed": f"有新提交 {target}，但 CI 没有通过：暂不更新",
        "error": f"检查失败：{_error(result)}",
    }.get(str(outcome), str(outcome))
    out = [head]
    if notes:
        out.append("版本说明（新的在前）：")
        out += [f"- {line}" for line in release_notes.lines(notes, language)]
    elif outcome in ("available", "ci_pending", "ci_failed"):
        out.append("这些提交没有新的版本说明（只有内部改动）")
    if outcome == "available":
        out.append(
            f"完成更新：完全退出并重新打开 {w('app')}（关闭时 Dashboard 服务自动更新）"
            if result.get("how") == RESTART_APP
            else "完成更新：在主会话说“更新 tsw”，或在会话外的终端运行 tsw host update"
        )
    return out
