# JSON payloads from the host are walked generically; unknown-type reports carry no signal.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""Claude Code hooks (DN001 §7.3): ``tsw guard <Event>`` reads the hook payload on stdin.

Hooks are the enforced boundary; skills and CLAUDE.md only describe the workflow. A hook never
crashes the session: an internal failure allows the action and reports the error on stderr.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw import lease
from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig, lease_minutes, load_config, resolve_repository
from tsw.events import EventDraft, utc_now
from tsw.home import Home, workdir_path
from tsw.host import inbox as inbox_mod
from tsw.host import session_messages, shell
from tsw.host.dashboard_service import SECRET_DIR
from tsw.host.identity import (
    HOST_CLI_COMMANDS,
    HOST_ENV,
    MAIN_SESSION_CLI_COMMANDS,
    SESSION_ENV,
    SETUP_CLI_COMMANDS,
    Identity,
    hooks_seen_path,
    resolve,
    within,
)
from tsw.host.plugin_copy import session_hint
from tsw.host.transcript import prompt_origin, turn_origins, typed_by_user
from tsw.host.transcript import via as origin_via
from tsw.ledger import Ledger
from tsw.machine import routine as routine_mod
from tsw.machine import session_titles as session_titles_mod
from tsw.machine import spares as spares_mod
from tsw.machine.ask_user import (
    dashboard_accept,
    dashboard_task,
    handoff_due,
    is_automated,
    session_message,
    session_message_via,
    user_words,
)
from tsw.machine.guards import extra_repo_ids, merge_authorized, repo_delivery
from tsw.machine.model import row_dict
from tsw.roles import RENDERED_DIR, WORKER, reread_notice
from tsw.storage.fs import atomic_write

WRITE_TOOLS = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
# Codex's edit tool (CX006 §4.1, measured M2): ``tool_input.command`` is the whole patch, and the
# files it writes are named in the patch's headers, relative to the session's folder.
APPLY_PATCH = "apply_patch"
EDIT_TOOLS = frozenset({*WRITE_TOOLS, APPLY_PATCH})
_PATCH_HEADER = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)[ \t]*$", re.MULTILINE
)
START_SESSION = "mcp__ccd_session__start_session"
SESSION_ACTIONS = {"title": "改标题", "archive": "归档"}  # DN002 §5.8
# The host's session-scheduling tools, and the tag every scheduled prompt of a session carries.
SCHEDULERS = ("CronCreate", "ScheduleWakeup")
SCHEDULED_TAG = "<scheduled-task"
# Under the data directory's cache/: what UserPromptSubmit saw of each session's current turn, in
# order (the orchestrator's: whether each prompt is the user's; a worker's: the message it
# recorded), with each ``prompt_id``, so Stop can read where the turn's messages came from
# (CC001 §6.1).
TURNS_DIR = "turns"
# When Stop cannot read the turn's source from the transcript, a turn begun by a message the user
# sent through workdeck looks like one the user typed in the app; only the latter may create
# sessions (CC001 §6.1). Said only then: a turn the transcript shows the user typed needs no such
# warning.
# Why a spare session is to be retired (DN002 §5.9), as the Stop reminder says it. A process that
# is not running is no reason (T380): the session is checked instead (spares.verify).
SPARE_REASONS = {
    "age": "建立超过 scheduling.spare.max_age_hours",
    "surplus": "超出 scheduling.spare.count",
    "disabled": "备用会话池已关闭",
}
# How a Codex main session dispatches whatever began its turn (CX006 §5.1, §6).
CODEX_DISPATCH = (
    "Codex 上任何一轮都可以建 worker 线程：attempt_start（user_turn 填 true）→ session_launch，"
    "不用备用会话。"
)
WORKDECK_TURN = (
    "这一轮若由 workdeck 发来的消息开始（没有 <cross-session-message> 包装的会话间消息），"
    "宿主不允许创建会话：不要调用 start_session，说明原因后直接结束，"
    "等用户下一次在 app 中说话时再做。"
)
TSW_OWNED = (
    "ledger",
    "runs",
    "todo",
    "config",
    "outbox",
    "legacy",
    "views",
    "cache",
    "locks",
    "roles",
)
_HASH = re.compile(
    r"\b(sha\d*sum|md5sum|shasum|certutil\s+-hashfile|get-filehash)\b", re.IGNORECASE
)
_EXECUTABLE = re.compile(r"\.(exe|dll|msi|sys|so|dylib|bin|com|appx|msix)\b", re.IGNORECASE)
_PYTHONS = {"python", "python3", "py", "pythonw"}
_PYTHON_VALUE_OPTIONS = {"-X", "-W", "--check-hash-based-pycs"}
_TSW_MODULES = ("tsw", "tsw.cli", "tsw.__main__")
_TSW_GLOBAL_OPTIONS = {"--home"}  # options of ``tsw`` that take a value
# gh options that take a value and may come before the command words (``gh -R o/r pr merge``).
_GH_VALUE_OPTIONS = {
    "-R",
    "--repo",
    "--hostname",
    "-X",
    "--method",
    "-H",
    "--header",
    "-f",
    "--raw-field",
    "-F",
    "--field",
    "-q",
    "--jq",
    "-t",
    "--template",
    "--input",
    "-p",
    "--preview",
    "--cache",
}
_TSW_GROUPS = {
    "task",
    "ledger",
    "config",
    "lease",
    "tool",
    "host",
    "review",
    "reviewer",
    "dashboard",
    "setup",
}
# Path fields of the tools that read or write files (CC008 CC-B12).
_PATH_FIELDS = ("file_path", "path", "notebook_path")
SECRET_REASON = (
    "CC-B12 Dashboard 令牌只给用户本人：会话不读取令牌目录。请用户在终端运行 tsw dashboard "
    "open；服务的状态用 tsw dashboard status"
)


def _command_words(command: str, depth: int = 0) -> list[str]:
    """Every word of a command line, redirection targets and ``$(…)`` commands included, read
    both with backslashes as escapes (bash) and as path separators (Windows paths)."""
    words: list[str] = []
    for literal in (False, True):
        for segment in shell.split(command, literal_backslash=literal):
            words.extend(segment.words)
            words.extend(segment.redirects)
            if depth < 3:
                for inner in segment.substitutions:
                    words.extend(_command_words(inner, depth + 1))
    return words


def touches_secret(tool: str, tool_input: Mapping[str, Any]) -> bool:
    """Whether a tool call reaches into the Dashboard token folder (CC008 CC-B12, T283).

    File tools: a path field (and Glob's pattern) with the folder as one of its parts. Shell
    tools: a word that is a path into the folder (it contains the folder name and a path
    separator); a word merely naming it, such as a search term, is not refused.
    """
    marker = SECRET_DIR.lower()
    if tool == APPLY_PATCH:
        return any(
            marker in [part.lower() for part in path.replace("\\", "/").split("/")]
            for path in patch_paths(str(tool_input.get("command") or ""))
        )
    if tool in ("Bash", "PowerShell"):
        for word in _command_words(str(tool_input.get("command") or "")):
            lowered = word.lower()
            if marker in lowered and ("/" in word or "\\" in word):
                return True
        return False
    fields = [*_PATH_FIELDS, "pattern"] if tool == "Glob" else _PATH_FIELDS
    for field in fields:
        value = tool_input.get(field)
        if isinstance(value, str) and value:
            parts = [part.lower() for part in value.replace("\\", "/").split("/")]
            if marker in parts:
                return True
    return False


def patch_paths(patch: str) -> list[str]:
    """The files an ``apply_patch`` patch adds, updates, deletes or moves to, as written."""
    return [m.group(1) for m in _PATCH_HEADER.finditer(patch.replace("\r\n", "\n"))]


def deny(event: str, reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": event,
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def context(event: str, text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


# ---------------------------------------------------------------------- pure rules


SETTINGS = "claude-settings"
MEMORY_REASON = (
    "worker 不写 Claude Code 的记忆目录：它按会话目录分开，以后的会话读不到，还会成为留给后续会话的"
    "指令入口。需要以后记住的决定与约定，写进报告的“决定与约定”一节，由主会话验收时转记"
)


def is_memory_file(path: Path) -> bool:
    """A file in a Claude Code memory directory (``~/.claude/projects/<folder>/memory/``)."""
    parts = [p.lower() for p in path.parts]
    return any(
        parts[i] == ".claude" and parts[i + 1] == "projects" and "memory" in parts[i + 3 : i + 4]
        for i in range(len(parts) - 3)
    )


def is_settings_file(home: Home, path: Path) -> bool:
    """A Claude Code settings file in the data directory or an execution directory under it.

    tsw writes the permission rules there (DN006 §6.3); a session that could edit them would
    grant itself permissions.
    """
    return (
        path.parent.name.lower() == ".claude"
        and path.name.lower().startswith("settings")
        and path.name.lower().endswith(".json")
        and within(path, home.root)
    )


def owned_top(home: Home, path: Path) -> str | None:
    """The tsw-owned top-level directory of the data directory that ``path`` is in, if any
    (``claude-settings`` for the permission settings tsw generates)."""
    if is_settings_file(home, path):
        return SETTINGS
    return next((top for top in TSW_OWNED if within(path, home.root / top)), None)


def owned_reason(top: str) -> str:
    if top == SETTINGS:
        return "数据目录与执行目录中的 .claude/settings*.json 由 tsw 生成，会话不能修改权限设置"
    if top == "config":
        return "数据目录的 config/ 只由 tsw 写入：主会话用 config_change / config_revert 修改配置"
    if top == "roles":
        return (
            "数据目录的 roles/ 由 tsw host render 从产品仓库的 plugin/roles/ 生成：改来源后重新运行"
            " tsw host render（主会话经用户确认后运行，或用户在终端运行）"
        )
    return f"数据目录的 {top}/ 只由 tsw 写入，请使用 tsw 工具"


def worker_start_text(who: Identity, home: Home) -> str:
    """What a worker is told when its session starts: only what is particular to this session.

    The rules every worker follows are in one place, the worker instructions at the top of the
    session's prompt (``roles/worker.md``, DN006 §6.2); this text points there instead of
    repeating them.
    """
    roots = "、".join(str(p) for p in who.writable_roots)
    copy = home.root / RENDERED_DIR / WORKER
    head = (
        f"你是 TaskSteward 任务 {who.task_id} 的 worker（attempt {who.attempt}）。"
        f"整个任务都按 worker 说明工作：本会话提示语开头的那份，副本在 {copy}"
        f"（由 tsw host render 从产品仓库的 plugin/roles/{WORKER} 生成）。"
    )
    if not who.brief_path:
        return (
            f"{head}还没有任务书：回复“就绪”后结束这一轮，等主会话投递任务书并发消息，"
            f"不要开始工作。只在可写路径内修改：{roots}。"
        )
    standby = (
        "待命中：可以先阅读，等主会话派发并发消息后再开始工作（派发时任务书按最新 revision "
        "重新生成）。"
        if who.phase == "standby"
        else ""
    )
    return (
        f"{head}任务书：{who.brief_path}（数据目录 {home.root} 中），是本任务的目标、交付与"
        f"验收。{standby}只在可写路径内修改：{roots}。主会话告诉你任务书已更新时，重新读取"
        "任务书（whoami 的 brief_revision），按新 revision 继续。"
    )


def same_dir(text: str, root: Path) -> bool:
    """Whether ``text`` names the directory ``root`` itself (case and separators aside)."""
    if not text.strip():
        return False
    try:
        return os.path.normcase(os.path.realpath(text)) == os.path.normcase(os.path.realpath(root))
    except (OSError, ValueError):
        return False


def tsw_owned_path(home: Home, path: Path) -> bool:
    return owned_top(home, path) is not None


def tsw_cli_args(program: shell.Program) -> list[str] | None:
    """The arguments ``tsw`` itself gets from a program invocation (after the interpreter's own
    options and the launcher or module), or None if it is not tsw."""
    args = list(program.args)
    if program.name == "tsw":
        return args
    if program.name in _PYTHONS:
        kind, value, rest = python_invocation(args)
        launcher = kind == "script" and value.replace("\\", "/").endswith("tsw_launch.py")
        if launcher or (kind == "module" and value in _TSW_MODULES):
            return list(rest)
    return None


def tsw_cli_command(program: shell.Program) -> str | None:
    """The ``tsw`` command a program invocation runs (``"tool run"``), or None if it is not tsw."""
    rest = tsw_cli_args(program)
    if rest is None:
        return None
    words: list[str] = []
    skip = False
    for arg in rest:
        if skip:
            skip = False
        elif arg in _TSW_GLOBAL_OPTIONS:
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    if not words:
        return ""
    return " ".join(words[:2]) if words[0] in _TSW_GROUPS else words[0]


def _asks_archive(args: Sequence[str]) -> bool:
    """``--archive`` or an abbreviation argparse would take for it (``--arch``; T371 review r6),
    among the arguments tsw itself gets (:func:`tsw_cli_args`: an interpreter's ``--`` is not
    tsw's, T371 review r7)."""
    for arg in args:
        if arg == "--":
            return False
        name = arg.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--") and "--archive".startswith(name):
            return True
    return False


def bash_problem(
    command: str,
    *,
    home: Home,
    push_allowed: bool,
    pr_allowed: bool,
    merge_allowed: bool = False,
    merge_repository: str | None = None,
    merge_host: str | None = None,
    worker: bool,
    cwd: Path | None = None,
    writable_roots: Sequence[Path] | None = None,
    orchestrator: bool = False,
    grants: Sequence[RepoGrant] | None = None,
) -> str | None:
    """Why a shell command is refused, or None (best effort: see :mod:`tsw.host.shell`).

    ``orchestrator``: the main session, which may also run the commands that update the host
    (``host render``, T282); the user's confirmation is the orchestrate skill's business.

    ``grants``: the worker's task's repositories, its own first (DN002 §5.10, T381); without
    them the single repository described by ``push_allowed`` … ``merge_host``.
    """
    if grants is None:
        grants = (
            RepoGrant(
                repo_id="",
                push=push_allowed,
                create_pr=pr_allowed,
                merge=merge_allowed,
                repository=merge_repository,
                host=merge_host,
            ),
        )
    if _HASH.search(command) and _EXECUTABLE.search(command):
        return "不对可执行文件求哈希（policies.executable_hashing），除非账本中有用户批准记录"
    facts = shell.analyze(command, cwd or home.root)
    for path in facts.writes:
        top = owned_top(home, path)
        if top is not None:
            return owned_reason(top)
        if writable_roots is not None and not any(within(path, r) for r in writable_roots):
            return f"只能写入本任务的可写路径（{path} 不在其中）"
    for program in facts.programs:
        cli = tsw_cli_command(program)
        if cli == "guard":
            # Hooks are run by the host, never from a session's shell: a hook records the user's
            # own words (DN006 §8.1a), so running it by hand would let a session invent them.
            return "hook 入口只由宿主调用，会话中不能运行 tsw guard"
        if cli in SETUP_CLI_COMMANDS:
            if not orchestrator:
                # Workers and the routine session must not install or update the host (DN009 §8,
                # CC008 §5.8); unrelated sessions never get here (no tsw hooks).
                return (
                    f"worker、例行会话、已撤销与待绑定的会话不能运行 tsw {cli}（安装与更新宿主）："
                    "请交给主会话，或请用户在会话外的终端运行"
                )
        elif cli in MAIN_SESSION_CLI_COMMANDS:
            if not orchestrator:
                return (
                    f"只有主会话可以在会话中运行 tsw {cli}：请交给主会话（它会先请用户确认），"
                    "或请用户在会话外的终端运行"
                )
        elif cli is not None and cli not in HOST_CLI_COMMANDS:
            return f"宿主会话中不能运行 tsw {cli}；写操作请使用 tsw MCP 工具"
        elif cli == "review threads" and _asks_archive(tsw_cli_args(program) or []):
            # Listing only reads; archiving is the user's own, in a terminal outside any session
            # (DN004 §3.5, T379). The command's own check knows Claude sessions only: a Codex
            # shell has no Claude marker, so the hook refuses it in every session (T371 r5 F12).
            return (
                "tsw review threads --archive 只由用户在会话外的终端运行，会话中都不能运行"
                "（包括主会话）：把命令交给用户"
            )
        if not worker:
            continue
        if program.name == "git":
            sub, _, here = shell.git_invocation(program.args, program.cwd)
            if sub == "push":
                grant = _grant_at(grants, here)
                if not grant.push:
                    return f"该仓库没有推送授权（{_key(grant, 'push')}）"
        elif program.name == "gh":
            words, _ = shell.split_options(program.args, _GH_VALUE_OPTIONS)
            lowered = [w.lower() for w in words]
            merging = lowered[:2] == ["pr", "merge"] or (
                lowered[:1] == ["api"] and any("merge" in w.lower() for w in program.args)
            )
            if merging:
                problem = merge_targets_problem(program.args, command, grants)
                if problem is not None:
                    return problem
            words = lowered
            if words[:2] == ["pr", "create"]:
                named, conflicting = _named_grant(grants, program.args)
                if conflicting:
                    return "gh pr create 的 -R / --repo 指向了不同的仓库：只写一个"
                grant = named or _grant_at(grants, program.cwd)
                if not grant.create_pr:
                    return (
                        f"创建 PR 需要仓库的 delivery.create_pr 授权（{_key(grant, 'create_pr')}）"
                    )
    return None


@dataclasses.dataclass(frozen=True)
class RepoGrant:
    """One repository of a worker's task and what the worker may do in it (DN002 §3.5, §5.10).

    ``repo_id`` is empty for a task described the old way (one repository, no ID at hand);
    ``worktree`` is ``<execution directory>/<id>`` for an extra repository, where its commands
    run."""

    repo_id: str
    push: bool = False
    create_pr: bool = False
    merge: bool = False
    repository: str | None = None  # owner/name
    host: str | None = None
    worktree: Path | None = None

    @property
    def site(self) -> str:
        return (self.host or "github.com").lower()

    @property
    def own(self) -> str:
        return (self.repository or "").lower()


def _key(grant: RepoGrant, name: str) -> str:
    return f"repositories.{grant.repo_id or '*'}.delivery.{name}"


def _grant_at(grants: Sequence[RepoGrant], here: Path) -> RepoGrant:
    """The repository a command running in ``here`` works in: an extra repository when ``here``
    is inside its worktree, the task's own otherwise (DN002 §5.10)."""
    for grant in grants[1:]:
        if grant.worktree is not None and within(here, grant.worktree):
            return grant
    return grants[0]


# The options of ``gh pr create`` that take a value (``-R`` included): a cluster of short
# options ends at the first of them, whose value is the rest of the cluster or the next argument.
_GH_SHORT_VALUES = frozenset("aBbFHlmprtTR")
_GH_LONG_VALUES = frozenset(
    {
        "--assignee",
        "--base",
        "--body",
        "--body-file",
        "--head",
        "--label",
        "--milestone",
        "--project",
        "--reviewer",
        "--title",
        "--template",
        "--recover",
        "--repo",
    }
)


def _repo_options(args: Sequence[str]) -> list[str]:
    """The values of every ``-R`` / ``--repo`` option of a ``gh pr create`` command line, read
    as gh reads them: separate, ``--repo=VALUE``, ``-RVALUE`` or ``-R=VALUE``, or at the end of
    a cluster of short options (``-dR VALUE``); a value another option takes (``-t -R…``,
    ``-tR…``, ``--title -R``) is not one."""
    values: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        following = args[i + 1] if i + 1 < len(args) else ""
        i += 1
        if arg == "--":
            break
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name == "--repo":
                values.append(value if eq else following)
            if name in _GH_LONG_VALUES and not eq:
                i += 1  # the next argument is this option's value
            continue
        if not arg.startswith("-") or arg == "-":
            continue
        for k, letter in enumerate(arg[1:], start=1):
            if letter not in _GH_SHORT_VALUES:
                continue
            rest = arg[k + 1 :]
            value = rest.removeprefix("=") if rest else following
            if not rest:
                i += 1
            if letter == "R":
                values.append(value)
            break
    return values


def _named_grant(grants: Sequence[RepoGrant], args: Sequence[str]) -> tuple[RepoGrant | None, bool]:
    """The task's repository the ``-R`` / ``--repo`` options name (``OWNER/NAME`` or
    ``HOST/OWNER/NAME``), if they name one; and whether they name different ones (refused: gh
    takes one of them, which one is not ours to guess), a registered and an unregistered one
    included (PR #112 review)."""
    found: list[RepoGrant] = []
    other = False
    for value in _repo_options(args):
        wanted = value.lower()
        match = next((g for g in grants if g.own and wanted in (g.own, f"{g.site}/{g.own}")), None)
        if match is None:
            other = True
        elif match not in found:
            found.append(match)
    return (found[0] if found else None), len(found) > 1 or (bool(found) and other)


# Options of ``gh pr merge`` / ``gh api`` whose values are free text, never a target repository.
_MERGE_TEXT_OPTIONS = {
    "-t",
    "--subject",
    "-b",
    "--body",
    "-F",
    "--body-file",
    "-A",
    "--author-email",
    "--match-head-commit",
    "-f",
    "--raw-field",
    "--field",
    "-X",
    "--method",
    "-H",
    "--header",
}
_PR_LINK = re.compile(r"https?://([^/]+)/([^/]+/[^/]+)/pull/\d+/?", re.I)
_API_MERGE = re.compile(r"/?repos/([^/]+/[^/]+)/pulls/\d+/merge", re.I)


def merge_problem(
    args: Sequence[str],
    command: str,
    allowed: bool,
    repository: str | None,
    host: str | None = None,
) -> str | None:
    """:func:`merge_targets_problem` for a task with a single repository."""
    grant = RepoGrant(repo_id="", merge=allowed, repository=repository, host=host)
    return merge_targets_problem(args, command, (grant,))


def merge_targets_problem(
    args: Sequence[str], command: str, grants: Sequence[RepoGrant]
) -> str | None:
    """Why a worker's ``gh`` merge is refused (decision 0003, DN002 §3.5, §5.10): no repository
    of the task lets the worker merge, or the target is not, or cannot be shown to be, one of
    the task's repositories that does.

    The merge must name its target explicitly, so that neither the working directory nor gh's
    default remote decides it: ``gh pr merge`` with ``-R`` / ``--repo`` or a PR link on the
    repository's host, ``gh api`` with the REST merge path. Every argument that could name a
    repository (anything with ``/`` or ``:``) and ``--hostname`` must agree with one and the
    same repository of the task; anything else, including clustered short options, other hosts
    and ``GH_REPO`` / ``GH_HOST``, is refused rather than guessed."""
    allowed = [g for g in grants if g.merge]
    if not allowed:
        return (
            "该任务的仓库没有合并授权（repositories.*.delivery.merge）："
            "PR 由主会话合并，worker 提交时用 merge_skipped 说明"
        )
    if re.search(r"\bGH_(REPO|HOST)\b", command):
        return "合并时不能用 GH_REPO / GH_HOST 改变目标仓库"
    known = [g for g in grants if g.own]
    words = [a for a in args if not a.startswith("-")]
    is_api = bool(words) and words[0].lower() == "api"
    # The host is always named (``-R HOST/OWNER/NAME``, ``--hostname HOST`` or a PR link): a bare
    # owner/name and the REST API resolve their host from gh's settings and environment
    # (``GH_HOST``), which the session may have changed.
    hostnames: list[str] = []
    named: list[RepoGrant] = []
    api_paths: list[RepoGrant] = []
    stray: list[str] = []
    skip_value = False
    for i, arg in enumerate(args):
        if skip_value:
            skip_value = False
            continue
        if arg in _MERGE_TEXT_OPTIONS:
            skip_value = True
            continue
        if any(
            arg.startswith(option + "=")
            for option in _MERGE_TEXT_OPTIONS
            if option.startswith("--")
        ):
            continue
        if arg in ("-R", "--repo", "--hostname") or arg.startswith(("--repo=", "--hostname=")):
            value = (
                arg.split("=", 1)[1] if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            )
            skip_value = "=" not in arg
            if arg.startswith("--hostname"):
                hostnames.append(value.lower())
                continue
            match = next((g for g in known if value.lower() == f"{g.site}/{g.own}"), None)
            if match is not None:
                named.append(match)
            else:
                stray.append(value)
            continue
        if "/" not in arg and ":" not in arg:
            continue
        link = _PR_LINK.fullmatch(arg)
        if link and not is_api:
            site, own = link.group(1).lower(), link.group(2).lower()
            match = next((g for g in known if g.site == site and g.own == own), None)
            if match is not None:
                named.append(match)  # a link carries its host
                continue
        path = _API_MERGE.fullmatch(arg) if is_api else None
        if path:
            match = next((g for g in known if g.own == path.group(1).lower()), None)
            if match is not None:
                api_paths.append(match)
                continue
        stray.append(arg)
    sites = {g.site for g in known}
    if len(set(hostnames)) > 1:
        return "合并时只能写一个 --hostname"
    stray += [h for h in hostnames if h not in sites]
    # gh api goes to github.com unless --hostname says otherwise; the path's owner/name and that
    # host together must be one of the task's repositories.
    for found in api_paths:
        match = next(
            (g for g in known if g.own == found.own and hostnames and g.site == hostnames[0]),
            None,
        )
        if match is not None:
            named.append(match)
        elif hostnames:
            stray.append(f"{hostnames[0]}/{found.own}")
    registered = "、".join(g.repository or "" for g in known) or "（未写明 repository）"
    if stray:
        return f"只能合并本任务仓库（{registered}）的 PR；无法确认的目标：{', '.join(stray)}"
    first = allowed[0]
    if is_api and not named:
        return (
            "只能用 gh pr merge 或带 --hostname 的 REST 合并接口"
            f"（--hostname {first.site} repos/<owner>/<name>/pulls/<n>/merge）合并"
        )
    if not named:
        targets = "；".join(f"-R {g.site}/{g.repository}" for g in allowed if g.repository)
        return (
            "合并须明确指向本任务仓库：gh pr merge <编号> "
            f"{targets or '-R <host>/<owner>/<name>'}，或使用该仓库的 PR 链接"
        )
    if len({(g.site, g.own) for g in named}) > 1:
        return "一条合并命令只能指向一个仓库：对每个仓库分别单独运行 gh pr merge"
    target = named[0]
    if not target.merge:
        return (
            f"仓库 {target.repo_id or target.repository} 没有合并授权"
            f"（{_key(target, 'merge')}）：PR 由主会话合并，worker 在报告中写明"
        )
    return None


def python_invocation(args: Sequence[str]) -> tuple[str, str, list[str]]:
    """What a Python command line runs, read as the interpreter reads its options:
    ``("code", CODE, rest)``, ``("module", NAME, rest)``, ``("script", PATH, rest)`` or
    ``("stdin", "", rest)``. Short options may be clustered (``-Bmtsw``, ``-Ic CODE``), and
    ``-c`` / ``-m`` / ``-W`` / ``-X`` take the rest of their cluster or the next argument."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            # The next argument is the script; ``-`` still means standard input.
            target = args[i + 1] if i + 1 < len(args) else "-"
            if target == "-":
                return "stdin", "", list(args[i + 2 :])
            return "script", target, list(args[i + 2 :])
        if arg == "-":
            return "stdin", "", list(args[i + 1 :])
        if arg.startswith("--"):
            i += 2 if arg in _PYTHON_VALUE_OPTIONS else 1
            continue
        if not arg.startswith("-"):
            return "script", arg, list(args[i + 1 :])
        consumed_next = False
        for j, flag_char in enumerate(arg[1:], start=1):
            if flag_char in "cmWX":
                value = arg[j + 1 :]
                if not value:
                    value = args[i + 1] if i + 1 < len(args) else ""
                    consumed_next = True
                if flag_char in "cm":
                    rest = list(args[i + 2 :] if consumed_next else args[i + 1 :])
                    return ("code" if flag_char == "c" else "module"), value, rest
                break
        i += 2 if consumed_next else 1
    return "stdin", "", []


# ---------------------------------------------------------------------- the hook


class Guard:
    def __init__(self, home: Home, env: Mapping[str, str], payload: Mapping[str, Any]) -> None:
        self.home = home
        self.env = env
        self.payload = payload
        self.cwd = Path(str(payload.get("cwd") or "."))
        self.machine = lease.this_machine()
        self.config: EffectiveConfig = load_config(home)
        self.ledger = Ledger(home, machine=self.machine)
        # The host that runs this hook: Codex names it with ``--host codex`` (CX006 §4.2).
        self.codex = env.get(HOST_ENV) == "codex"

    def identity(self) -> Identity:
        with self.ledger.view() as conn:
            return resolve(conn, self.home, self.env, self.cwd)

    def _note_hooks_seen(self, who: Identity) -> None:
        """Remember that the host ran tsw's hooks for this session (``whoami.hooks``, CX006
        §3.3): a cache marker, never a ledger fact."""
        if not who.session_id:
            return
        try:
            atomic_write(hooks_seen_path(self.home, who.session_id), b"")
        except OSError as exc:  # a missing marker only makes whoami say "unseen"
            print(f"tsw guard: hooks marker not written: {exc}", file=sys.stderr)

    def _from_session(self, prompt: str) -> bool:
        """A message another session sent through tsw's ``session_send`` (CX006 §5.4): never
        the user's words. Only with the marker and a matching record; otherwise the user's."""
        try:
            return session_messages.delivered(self.home, prompt) is not None
        except Exception:  # a broken record makes it the user's, never a lost message
            return False

    def run(self, event: str) -> dict[str, Any] | None:
        who = self.identity()
        if event == "SessionStart":
            self._note_hooks_seen(who)
        if who.role == "spare" or (who.pending and who.pending_role == "spare"):
            return self._spare(event, who)
        if who.role == "none":
            if who.pending and who.pending_role == "routine":
                if event == "SessionStart":
                    return context(
                        "SessionStart",
                        "这个会话正在作为 TaskSteward 的例行会话创建，主会话随后会完成绑定。"
                        "先调用 whoami：role 为 routine 时调用 routine_board 开始；仍未绑定"
                        "（pending）时结束这一轮，主会话完成绑定后会发消息通知你。",
                    )
                if event == "PreToolUse":
                    tool = str(self.payload.get("tool_name") or "")
                    if tool in EDIT_TOOLS or tool in ("Bash", "PowerShell", START_SESSION):
                        return deny(
                            "PreToolUse", "CC-B10 例行会话还没有绑定：等主会话完成绑定后再操作"
                        )
                return None
            if who.pending and event == "SessionStart":
                return context(
                    "SessionStart",
                    f"这个会话正在为 TaskSteward 任务 {who.task_id}（attempt {who.attempt}）创建，"
                    "主会话随后会完成绑定。先调用 whoami：role 为 worker 且 phase 为 live 时"
                    "按任务书开始工作；phase 为 standby 时是预启动的待命会话，可以先阅读任务书，"
                    "但不开始工作，结束这一轮，等主会话派发后发来的消息；仍未绑定（pending）时"
                    "结束这一轮，主会话完成绑定后会发消息通知你。",
                )
            if who.pending and event == "PreToolUse":
                tool = str(self.payload.get("tool_name") or "")
                if tool in EDIT_TOOLS or tool in ("Bash", "PowerShell", START_SESSION):
                    return deny(
                        "PreToolUse",
                        "本会话还没有绑定到 attempt：等主会话完成绑定、whoami 返回 worker 后再操作",
                    )
            return None
        if who.role == "revoked" and event not in ("SessionStart", "PreToolUse"):
            return None
        handler = getattr(self, f"on_{event}", None)
        return None if handler is None else handler(who)

    def _spare(self, event: str, who: Identity) -> dict[str, Any] | None:
        """A session of the spare pool before it is claimed (DN002 §5.9, CC001 §3.1)."""
        if event == "SessionStart":
            return context(
                "SessionStart",
                f"你是 TaskSteward 的备用会话 {who.spare_id}，不绑定任何任务：现在只回复“备用会话"
                "就绪”后结束这一轮。之后的第一条消息决定用途（见本会话的提示语）。",
            )
        if event == "PreToolUse":
            tool = str(self.payload.get("tool_name") or "")
            if tool in EDIT_TOOLS or tool in ("Bash", "PowerShell", START_SESSION):
                # CC-B10: nothing is done before the session is claimed.
                return deny(
                    "PreToolUse",
                    "CC-B10 备用会话还没有被认领：现在只回复“备用会话就绪”，等第一条消息",
                )
            return None
        if event == "UserPromptSubmit" and not who.pending and who.session_id:
            prompt = str(self.payload.get("prompt") or "")
            if is_automated(prompt) or self._from_session(prompt):
                return None  # its first prompt, or another session's message: not the user's
            session_id = who.session_id

            def build(ctx: CommitContext) -> list[EventDraft]:
                return spares_mod.direct_claim(ctx.conn, session_id)

            try:
                self.ledger.commit(
                    Command(
                        actor={"role": "user", "session_id": session_id, "via": event},
                        input={"op": "spare_direct_claim"},
                        build=build,
                    )
                )
            except Exception as exc:  # recording must never block the user's message
                print(f"tsw guard: spare claim not recorded: {exc}", file=sys.stderr)
            return context(
                "UserPromptSubmit",
                "这条消息是用户发来的（不是主会话的派发）：本会话从现在起是用户的普通对话，不是 "
                "TaskSteward 的 worker。按会话提示语先用 mcp__ccd_session_mgmt__set_session_title "
                f"（session_id 为 {session_id}）把标题改成这条消息的简短概括，再照常回答。",
            )
        return None

    def _moved_notice(self, who: Identity) -> str | None:
        """A claimed spare session's message that came before its move took effect (§5.9)."""
        if not who.spare_id or not who.task_id or not who.attempt:
            return None
        try:
            with self.ledger.view() as conn:
                row = spares_mod.claimed_for(conn, who.task_id, who.attempt)
        except Exception:  # a hint never blocks the session
            return None
        if row is None or row["move_outcome"] != "moved" or not row["moved_to"]:
            return None
        if within(self.cwd, Path(str(row["moved_to"]))):
            return None
        return (
            f"目录还没移到 {row['moved_to']}（移动在上一轮结束、会话空闲后才生效）：这一轮不要开始"
            "工作，直接再调用 spare_moved（outcome: moved），按返回的 wake 通知主会话，然后结束"
            "这一轮；主会话会再发开始的消息。"
        )

    # ------------------------------------------------------------------ events

    def on_SessionStart(self, who: Identity) -> dict[str, Any]:
        if who.role == "revoked":
            return context(
                "SessionStart",
                f"本会话绑定的 TaskSteward {_bound_name(who)} 已{who.phase}，"
                "只能阅读，不能再写入或调用写工具。",
            )
        if who.role == "routine":
            return context(
                "SessionStart",
                f"你是 TaskSteward 的例行会话（{who.attempt}，数据目录 {self.home.root}）。"
                "每次运行（定时提示或主会话的消息）：调用 routine_board；按 maintenance 设定定时"
                "任务（arm：有 replace 时先 CronDelete，再 CronCreate，recurring: true，cron 与 "
                "prompt 原样，然后 routine_armed 登记），逐行执行 jobs（有 fetch 的先按 tool 与 "
                "arguments 取数，再调用 routine_run：参数为该行的 run（没有 run 时为 job_id），"
                "不用传 fetched，取到的结果由 tsw 的 hook 记下；工具报错或返回错误时 fetched 为它"
                "返回的原文，照样 routine_run；没有 fetch 的直接 routine_run）。每次 routine_run "
                "之后：forward.send 为 true 时用 mcp__ccd_session_mgmt__send_message 把 message "
                "原样发给 session_id；返回 next 时按 next 的 tool 与 arguments 取数，再用 "
                "next.run 调用 routine_run，直到不再返回 next（不管多少次，一次一步；"
                "读哪一页、哪些消息由 tsw 决定，不要自己转抄、截断或合并）。"
                "有 disarm 时（关闭了例行会话）按它的 do 做：CronDelete 删除 job_ref，再 "
                "routine_disarmed 登记，按结果的 forward 把消息发给主会话，不执行例行项。"
                "有 clear_context 时最后调用 "
                'mcp__ccd_session_mgmt__clear_session(session_id="self")。'
                "不作任何判断，不改文件、不运行命令、不建会话；遇到问题发消息告诉主会话"
                "（routine_board 的 orchestrator_session：当前持有调度租约的主会话）。",
            )
        if who.role == "worker":
            notice = self._instructions_notice(who)
            text = worker_start_text(who, self.home)
            return context("SessionStart", f"{text}{notice}" if notice else text)
        lines = [f"你是 TaskSteward 主会话（数据目录 {self.home.root}）。"]
        with self.ledger.view() as conn:
            stood = lease.stood_down(conn, who.session_id)
            holder = lease.orchestrator_session(conn)
        if stood is not None:
            # A session that gave the lease up does not take it back by itself (DN001 §6.4).
            via = "被接管" if stood.get("via") == "takeover" else "让出"
            now_held = f"现在由 {holder} 持有" if holder else "现在没有主会话持有"
            lines.append(
                f"本会话已于 {stood.get('stood_down_at')} {via}调度租约（{now_held}），只读运行："
                "不派发、不验收、不处理回传，也不自动领回。只有用户在本会话中要求本会话重新担任"
                "主会话时才调用 lease_acquire。"
            )
            stale = session_hint(self.env)
            if stale:
                lines.append(stale)
            return context("SessionStart", "".join(lines))
        try:
            # Taken even with an invalid configuration: config_change needs the lease to repair
            # it (DN003 §7.1).
            self.ledger.commit(
                lease.acquire(
                    str(who.session_id),
                    machine=self.machine,
                    lease_minutes=lease_minutes(self.config),
                    actor={"role": "orchestrator", "session_id": who.session_id},
                )
            )
            lines.append("已持有调度租约。")
        except Exception as exc:  # another orchestrator holds it: read-only
            lines.append(f"未取得调度租约，本会话只读运行（{exc}）。")
        if not self.config.valid:
            lines.append(
                "配置无效，除 config_change / config_revert 外的写工具都会被拒绝："
                "用 config_show 查看问题，再用 config_change 修复。"
            )
        else:
            with self.ledger.view() as conn:
                items = inbox_mod.attention(
                    conn, self.ledger.storage, self.config, routine_mod.load_cache(self.home)
                )
            summary = "，".join(
                f"{k} {len(v) if k != 'inbox' else v[0]['count']}" for k, v in items.items()
            )
            lines.append(f"attention：{summary}。按 orchestrate skill 处理。")
        stale = session_hint(self.env)
        if stale:
            lines.append(stale)
        return context("SessionStart", "".join(lines))

    def on_PreToolUse(self, who: Identity) -> dict[str, Any] | None:
        tool = str(self.payload.get("tool_name") or "")
        tool_input: Mapping[str, Any] = self.payload.get("tool_input") or {}
        if touches_secret(tool, tool_input):
            return deny("PreToolUse", SECRET_REASON)
        if who.role == "revoked":
            if tool in EDIT_TOOLS or tool in ("Bash", "PowerShell", START_SESSION):
                return deny(
                    "PreToolUse",
                    f"本会话绑定的 {_bound_name(who)} 已{who.phase}，不能再写入；请回到主会话",
                )
            return None
        if who.role == "routine" and (
            tool in EDIT_TOOLS or tool in ("Bash", "PowerShell", START_SESSION)
        ):
            # CC-B11 (CC008 §3): the routine session runs the routine board and nothing else.
            return deny(
                "PreToolUse",
                "CC-B11 例行会话只执行例行表（routine_board）中的例行项：不编辑文件、不运行命令、"
                "不建会话；其余事项发消息交主会话。确属需要时请用户自己执行",
            )
        if who.role == "worker" and not who.cwd_consistent and tool in (*EDIT_TOOLS, "Bash"):
            command = str(tool_input.get("command") or "") if tool == "Bash" else ""
            if not self._returns_to_root(command, who):
                return deny(
                    "PreToolUse",
                    "会话目录与 attempt 的执行目录不一致，先 cd 回执行目录："
                    f"{'、'.join(str(p) for p in who.writable_roots)}",
                )
        if tool in WRITE_TOOLS:
            problem = self._write_problem(who, str(tool_input.get(WRITE_TOOLS[tool]) or ""))
            return None if problem is None else deny("PreToolUse", problem)
        if tool == APPLY_PATCH:
            # Codex's edit tool: every file the patch writes is checked like Edit's target
            # (CX006 §4.4), relative to the session's folder.
            for written in patch_paths(str(tool_input.get("command") or "")):
                problem = self._write_problem(who, written)
                if problem is not None:
                    return deny("PreToolUse", problem)
            return None
        if tool == "Bash":
            grants: tuple[RepoGrant, ...] = (RepoGrant(repo_id=""),)
            if who.role == "worker" and who.task_id:
                grants = self._grants(who.task_id, who.attempt)
            problem = bash_problem(
                str(tool_input.get("command") or ""),
                home=self.home,
                push_allowed=False,
                pr_allowed=False,
                grants=grants,
                worker=who.role == "worker",
                orchestrator=who.role == "orchestrator",
                cwd=self.cwd,
                writable_roots=who.writable_roots if who.role == "worker" else None,
            )
            return None if problem is None else deny("PreToolUse", problem)
        if tool in SCHEDULERS and who.role in ("worker", "orchestrator", "routine"):
            # A scheduled prompt reaches the session like a user's message. Untagged, a worker's
            # would be recorded as the user's answer (found by the live host-e2e scenario,
            # DN006 §8.1a), and the orchestrator's would count as the user's turn, where the Stop
            # hook asks for prestarts that cannot be made (CC008 CC-S6).
            prompt = str(tool_input.get("prompt") or "")
            if not prompt.lstrip().startswith(SCHEDULED_TAG):
                return deny(
                    "PreToolUse",
                    f"定时提示必须以 {SCHEDULED_TAG}> 开头（以 </scheduled-task> 结束），"
                    "这样它不会被当成用户本人的消息",
                )
            return None
        if tool == START_SESSION and who.role == "orchestrator":
            if same_dir(str(tool_input.get("cwd") or ""), self.home.root):
                # A successor main session (CC006 §11.4, T283): opened in the data directory it
                # resolves as the orchestrator, and the scheduling lease keeps one writer.
                return None
            name = str(tool_input.get("name") or "")
            with self.ledger.view() as conn:
                row = conn.execute(
                    "SELECT 1 FROM attempts WHERE phase = 'starting' AND generation_valid = 1 "
                    "AND session_name = ?",
                    (name,),
                ).fetchone()
                newest = routine_mod.latest(conn)
                # A spare session spare_start recorded and not made yet (DN002 §5.9).
                spare = conn.execute(
                    "SELECT 1 FROM spares WHERE status = 'starting' AND session_ref IS NULL "
                    "AND session_name = ?",
                    (name,),
                ).fetchone()
            routine = (
                newest is not None
                and newest["status"] == "starting"
                and newest["session_name"] == name
            )
            if row is None and not routine and spare is None:
                return deny(
                    "PreToolUse",
                    "先用 attempt_start（例行会话用 routine_start，备用会话用 spare_start）落账"
                    "再创建会话；"
                    "会话名必须是当前有效代次的名称",
                )
        return None

    def _write_problem(self, who: Identity, written: str) -> str | None:
        """Why an edit tool may not write ``written`` (relative to the session's folder), or
        None: tsw's own folders, the permission settings, outside a worker's writable paths."""
        target = Path(written)
        if not target.is_absolute():
            target = self.cwd / target
        top = owned_top(self.home, target)
        if top is not None:
            return owned_reason(top)
        if who.role == "worker" and not any(within(target, root) for root in who.writable_roots):
            if is_memory_file(target):
                return MEMORY_REASON
            return f"只能写入本任务的可写路径：{'、'.join(str(p) for p in who.writable_roots)}"
        return None

    def on_PostToolUse(self, who: Identity) -> dict[str, Any] | None:
        """The routine session fetched data for a routine job: tsw keeps the tool result for
        ``routine_run``, so the session does not copy it (CC006 §6.2, T286)."""
        tool = str(self.payload.get("tool_name") or "")
        if who.role != "routine" or tool not in routine_mod.capture_tools():
            return None
        kept = routine_mod.record_fetch(
            self.home,
            self.payload.get("tool_input"),
            self.payload.get("tool_response"),
            utc_now(),
        )
        if not kept:
            return None
        return context(
            "PostToolUse",
            "tsw 已记下这次取数的结果：用 run（或 next.run）直接调用 routine_run，不用传 fetched。",
        )

    def on_UserPromptSubmit(self, who: Identity) -> dict[str, Any] | None:
        prompt = str(self.payload.get("prompt") or "")
        from_session = self._from_session(prompt)
        if who.role == "orchestrator":
            # Appended, not replaced: a message injected while the turn runs fires this hook too
            # (T334 probe C1) and must not change who began the turn (CC008 CC-S6, F-T338-1).
            automated = is_automated(prompt) or from_session
            self._note_prompt(who, prompt, None, user_turn=not automated)
            command_id = None if automated else dashboard_task(user_words(prompt))
            accepted = None if automated else dashboard_accept(user_words(prompt))
            if accepted is not None:
                # The follow-up picks from the Dashboard's 验收对话框 (DN006 §8.10, T376).
                task_id, command_id = accepted
                if self.codex:
                    # Codex has no user-turn limit on creating threads (CX006 §6, r9 F16).
                    return context(
                        "UserPromptSubmit",
                        f"这是用户在 Dashboard 验收 {task_id} 时对 follow-up 的选择（command_id "
                        f"{command_id}）：按 orchestrate skill 的“Dashboard 验收对话框发来的 "
                        "follow-up 选择”处理（标记之后是用户的话；验收已由 Dashboard 记下，不要再"
                        "登记；同一 command_id 已处理过的不再处理）。转成的任务可以在这一轮派发："
                        f"{CODEX_DISPATCH}",
                    )
                return context(
                    "UserPromptSubmit",
                    f"这是用户在 Dashboard 验收 {task_id} 时对 follow-up 的选择（command_id "
                    f"{command_id}）：按 orchestrate skill 的“Dashboard 验收对话框发来的 follow-up "
                    "选择”处理（标记之后是用户的话；验收已由 Dashboard 记下，不要再登记；同一 "
                    "command_id 已处理过的不再处理）。这一轮由 Dashboard 投递的这条消息开始时，不是"
                    "用户在 app 中输入的，不能新建会话，派发用待命会话或备用会话。",
                )
            if command_id is None:
                return None
            # A task request from the Dashboard's 「新建任务」 (DN002 §5.9, T363).
            if self.codex:
                return context(
                    "UserPromptSubmit",
                    f"这是用户在 Dashboard「新建任务」中写下的任务请求（command_id {command_id}）："
                    "按 orchestrate skill 的“Dashboard 发来的新建任务”受理（标记之后是用户原话；"
                    "同一 command_id 已受理过的不再受理），可以派发时在这一轮派发："
                    f"{CODEX_DISPATCH}",
                )
            return context(
                "UserPromptSubmit",
                f"这是用户在 Dashboard「新建任务」中写下的任务请求（command_id {command_id}）："
                "按 orchestrate skill 的“Dashboard 发来的新建任务”受理（标记之后是用户原话；"
                "同一 command_id 已受理过的不再受理）。标记不说明消息由谁输入：这一轮由 Dashboard "
                "投递的这条消息开始时，不是用户在 app 中输入的，不能新建会话，派发用待命会话或备用"
                "会话；这一轮由用户在 app 中亲手输入开始（包括用户自己粘贴了标记，或这条消息在用户"
                "的一轮中途到达）时，这一轮仍是用户的，照常新建会话、不用备用会话。",
            )
        if who.role != "worker":
            return None
        notes: list[str] = []
        # A message another session sent through tsw is not the user's: never recorded.
        recorded = (
            self._record_answer(who, prompt) if self.config.valid and not from_session else None
        )
        # Where the message came from can be read only at Stop (CC001 §6.1). Every prompt of
        # the turn is noted, recorded or not, so Stop can pair them with the turn's entries in
        # order; a message injected while the turn runs (T334) joins the earlier ones.
        self._note_prompt(who, prompt, recorded)
        if recorded is not None and recorded.get("request_id"):
            notes.append(
                f"这条用户消息已记录为 {recorded['message_id']}（问题 {recorded['request_id']}）。"
                "它回答了问题时，用 user_answer 引用这个编号登记答复；它修改了任务的目标、范围或"
                "验收时，登记答复后再用 requirement_change 引用这个编号登记需求变更。"
            )
        elif recorded is not None:
            notes.append(
                f"这条用户消息已记录为 {recorded['message_id']}。它修改了任务的目标、范围或验收"
                "（包括任务已提交或已完成后用户追加的要求）时，用 requirement_change 引用这个"
                "编号登记需求变更，再继续工作、评审并重新提交；要求把某些事记成 follow-up（以后再"
                "做）时，用 follow_up_record 引用这个编号记录；只是讨论或任务内的澄清时不登记。"
            )
        reread = self._instructions_notice(who)
        if reread:
            notes.append(reread)
        moved = self._moved_notice(who) if spares_mod.START_TAG in prompt else None
        if moved:
            notes.append(moved)
        # Only the user asks for a report: an injected message (another session, the worker's own
        # first prompt, which quotes the instructions about ``[report]``) never does.
        if "[report]" in prompt and not is_automated(prompt) and not from_session:
            send = "tsw 的 session_send" if self.codex else "mcp__ccd_session_mgmt__send_message"
            notes.append(
                "用户要求回传（[report]）：先用 progress_note 记录用户决定、已做动作与影响范围，"
                f"再用 {send} 通知主会话："
                f"{self._wake_hint()}"
            )
        return context("UserPromptSubmit", "".join(notes)) if notes else None

    def _instructions_notice(self, who: Identity) -> str | None:
        """Once per newer version: read the worker instructions again (DN006 §6.2)."""
        try:
            with self.ledger.view() as conn:
                found = conn.execute(
                    "SELECT session_name FROM attempts WHERE task_id = ? AND attempt = ?",
                    (who.task_id, who.attempt),
                ).fetchone()
            return reread_notice(self.home.root, found["session_name"] if found else None)
        except Exception:  # a hint never blocks the session
            return None

    def _wake_hint(self) -> str:
        """Where a worker's message to the orchestrator goes: the lease holder (DN001 §6.3)."""
        if self.config.valid and not self.config.get("scheduling.wake.worker_message_parent"):
            return "配置关闭了 worker 的唤醒消息，不发送（记录已在账本中）。"
        try:
            with self.ledger.view() as conn:
                target = lease.orchestrator_session(conn)
        except Exception:  # a hint never blocks the user's message
            target = None
        if target is None:
            return (
                "现在没有主会话持有调度租约（例如正在交接），不发送。progress_note 不进入主会话"
                "的 inbox：在回复中告诉用户这次回传还没有送达主会话，等新主会话领取租约后"
                "（whoami 的 orchestrator_session 不为 null）再发给它。"
            )
        field = "to" if self.codex else "session_id"
        return (
            f"{field} 为 {target}（当前持有调度租约的主会话，whoami 的 orchestrator_session；"
            '不要发给 "parent"）。'
        )

    def _record_answer(self, who: Identity, prompt: str) -> dict[str, Any] | None:
        """Record the user's words in the worker's session (DN006 §8.1a, DN002 §5.1a): an
        answer to its open question or the source of a requirement change."""
        if who.phase != "live" or not who.task_id or not who.session_id:
            return None
        task_id, session_id = who.task_id, who.session_id
        out: dict[str, Any] = {}

        prompt_id = self._prompt_id()

        def build(ctx: CommitContext) -> list[EventDraft]:
            draft = session_message(ctx.conn, task_id, session_id, prompt, prompt_id=prompt_id)
            if draft is not None:
                out.update(draft.data)
            return [] if draft is None else [draft]

        try:
            self.ledger.commit(
                Command(
                    actor={"role": "user", "session_id": session_id, "via": "UserPromptSubmit"},
                    input={"op": "session_message", "prompt": prompt},
                    build=build,
                )
            )
        except Exception as exc:  # recording must never block the user's message
            print(f"tsw guard: session message not recorded: {exc}", file=sys.stderr)
            return None
        return out or None

    def on_Stop(self, who: Identity) -> dict[str, Any] | None:
        again = bool(self.payload.get("stop_hook_active"))
        if who.role == "orchestrator":
            turn = self._take_turn(who)
            if again or not self.config.valid:
                return None
            # Who began the turn: the host's record of its first message, read now that it is
            # written; what the hook saw of that message when it cannot be read (CC-S6).
            known = typed_by_user(self._start_origin(turn))
            user_turn = known if known is not None else self._began_with_user(turn)
            reasons: list[str] = []
            with self.ledger.view() as conn:
                pending = inbox_mod.inbox(conn, self.ledger.storage, self.config)
                due = handoff_due(conn, utc_now())
                # Only the user's own turn can create sessions (G-WINDOW): elsewhere a reminder
                # could not be acted on. A session reading while another holds the lease neither.
                may_dispatch = self._may_dispatch(conn, who)
                prestart = (
                    inbox_mod.needs_prestart(conn, self.config)
                    if user_turn and may_dispatch
                    else []
                )
                # Renaming and archiving create no session: any turn of the lease holder can.
                sessions = session_titles_mod.pending(conn, self.config) if may_dispatch else []
                # The spare pool (DN002 §5.9): retiring archives (any turn); adding creates
                # sessions (the user's turn only).
                pool = inbox_mod.spare_attention(conn, self.config) if may_dispatch else []
                in_use = inbox_mod.working(conn) or spares_mod.ever(conn)
                routine = (
                    inbox_mod.routine_attention(
                        conn, self.config, routine_mod.load_cache(self.home)
                    )
                    if may_dispatch
                    else []
                )
            state = routine[0]["state"] if routine else None
            if pending and may_dispatch:
                reasons.append(
                    f"还有 {len(pending)} 条未处理的回传，先调用 inbox 处理并 inbox_ack。"
                )
            if due and may_dispatch:
                reasons.append(
                    f"有 {len(due)} 个 worker 会话中的问题已超时无人回复："
                    "运行 sync 转交，再按 inbox 处理。"
                )
            if state == "stale":
                reasons.append(
                    "例行会话已超过几个间隔没有运行（attention 的 routine 为 stale）：用 "
                    f"mcp__ccd_session_mgmt__send_message 给它（{routine[0].get('session_id')}）"
                    "发消息“运行 routine_board”，让它重新设定定时任务。"
                )
            if state == "attached":
                # Not limited to the user's turn: detaching creates no session (CC006 §6.1).
                reasons.append(
                    f"例行会话 routine-g{routine[0].get('generation')}"
                    f"（{routine[0].get('session_id')}）还挂在本会话名下（attention 的 routine 为 "
                    "attached），它每结束一轮都会唤醒你：调用 "
                    "mcp__ccd_session_mgmt__detach_session(session_id=它的会话 ID)，成功后 "
                    f"routine_detached（generation: {routine[0].get('generation')}）。"
                    "它已经分离或不是本会话启动的（get_session 的 detached 为 true，或 "
                    "parentSessionId 不是本会话）时，同样调用 routine_detached，在 note 中写明。"
                )
            if state == "retiring":
                # Not limited to the user's turn: messaging and archiving create no session.
                item = routine[0]
                gen = item.get("generation")
                sid = item.get("session_id")
                if item.get("step") == "disarm":
                    reasons.append(
                        f"例行会话已关闭（routine.enabled=false），但 routine-g{gen}（{sid}）还带着"
                        "定时任务，app 不让归档它（attention 的 routine 为 retiring，step 为 "
                        "disarm）：用 mcp__ccd_session_mgmt__send_message 给它发消息“运行 "
                        "routine_board”，它删除定时任务后会告诉你。已经发过就直接结束。"
                    )
                else:
                    reasons.append(
                        f"例行会话已关闭，routine-g{gen}（{sid}）"
                        + (
                            f"删除定时任务 {item['unconfirmed']} 没有得到确认（归档可能仍被拒）"
                            if item.get("unconfirmed")
                            else "已没有要删除的定时任务"
                        )
                        + "（attention 的 routine 为 retiring，step 为 archive）：调用 "
                        f"mcp__ccd_session_mgmt__archive_session(session_id={sid}, "
                        "reason=例行会话已关闭)，成功后 routine_archived"
                        f"（generation: {gen}，result 为返回原文）。"
                        "仍被拒时请用户在侧栏归档它，用 get_session 读回后同样 routine_archived"
                        "（note 写明）。"
                    )
            if sessions:
                names = "、".join(
                    f"{item['task_id']} {item['attempt']}（{SESSION_ACTIONS[item['action']]}）"
                    for item in sessions
                )
                steps = (
                    "按 orchestrate skill 逐个调用 session_apply（task_id、attempt、action），"
                    "由 tsw 改 Codex 线程的标题或归档并记录。用户改过的标题 tsw 会直接跳过，"
                    "不要自己改名。"
                    if self.codex
                    else "按 orchestrate skill 逐个处理：get_session → session_check → 按返回改名"
                    "（set_session_title）或归档（archive_session）→ session_record。"
                    "用户改过的标题 session_check 会直接跳过，不要自己改名。"
                )
                reasons.append(
                    "有 worker 会话的标题或归档还没跟上任务状态（attention 的 sessions）："
                    f"{names}。{steps}"
                )
            if state == "missing" and user_turn:
                reasons.append(
                    "这是用户的 turn：例行会话还没有启动（attention 的 routine 为 missing）。"
                    "按 orchestrate skill 启动：routine_start（user_turn: true）→ start_session → "
                    "routine_bind。用户关闭了例行会话时说明原因后直接结束。"
                )
            if prestart and self.codex:
                # No dispatch window on Codex (CX006 §6): any turn can start a thread.
                names = "、".join(str(item["task_id"]) for item in prestart)
                reasons.append(
                    f"{names} 还没有会话（attention 的 needs_prestart）。"
                    "按 orchestrate skill 为它们预启动：attempt_start（purpose: prestart）→ "
                    "session_launch。确实不该现在预启动时（例如用户要求先不开始），说明原因后"
                    "直接结束。"
                )
            elif prestart:
                names = "、".join(str(item["task_id"]) for item in prestart)
                reasons.append(
                    f"这是用户的 turn，结束后就不能再创建会话：{names} 还没有会话（attention 的 "
                    "needs_prestart）。按 orchestrate skill 为它们预启动：attempt_start"
                    "（purpose: prestart，user_turn: true）→ start_session → attempt_reconcile。"
                    "确实不该现在预启动时（例如用户要求先不开始），说明原因后直接结束。"
                )
            spare = pool[0] if pool else {}
            if spare.get("verify"):
                names = "、".join(str(item["spare_id"]) for item in spare["verify"])
                reasons.append(
                    f"有备用会话的进程不在运行（attention 的 spares.verify）：{names}。不要归档：先"
                    "逐个 mcp__ccd_session_mgmt__get_session(session_id) 核对，再 spare_check"
                    "（仍在且 isArchived 为 false 为 present，保留并仍可认领；isArchived 为 true "
                    "为 archived；找不到为 missing；result 为返回原文；调用出错但不是找不到时"
                    "不记录）。"
                )
            if spare.get("retire"):
                names = "、".join(
                    f"{item['spare_id']}（{SPARE_REASONS.get(item['reason'], item['reason'])}）"
                    for item in spare["retire"]
                )
                reasons.append(
                    f"有备用会话要退役（attention 的 spares.retire）：{names}。逐个调用 "
                    "mcp__ccd_session_mgmt__archive_session(session_id, reason=备用会话退役)，"
                    "再 spare_close（outcome：archived；会话已不存在或已归档为 missing；被拒为 "
                    "failed，result 为返回原文）。"
                )
            # Only once tsw is in use (a task has a session, or the pool had one): a fresh
            # install's first turns are not held up for spares nobody asked for yet.
            # A Codex data directory needs no spares: any turn can start a thread (CX006 §6).
            needs = int(spare.get("needs") or 0) if user_turn and in_use and not self.codex else 0
            if needs:
                reasons.append(
                    f"这是用户的 turn，结束后就不能再创建会话：备用会话池还差 {needs} 个"
                    "（attention "
                    "的 spares.needs）。按 orchestrate skill 补充：spare_start（user_turn: true）→ "
                    "start_session → spare_reconcile，逐个进行。用户关闭了备用会话池时说明原因后"
                    "直接结束。"
                )
            if (
                (prestart or needs or (state == "missing" and user_turn))
                and known is None
                and not self.codex
            ):
                reasons.append(WORKDECK_TURN)
            return {"decision": "block", "reason": "".join(reasons)} if reasons else None
        if who.role == "routine":
            # Nothing to check; the end of the turn is kept as live evidence (T250).
            routine_mod.record_turn_end(self.home, utc_now())
            return None
        if who.role != "worker":
            return None
        with self.ledger.view() as conn:
            row = row_dict(
                conn.execute(
                    "SELECT status, substate FROM tasks WHERE task_id = ?", (who.task_id,)
                ).fetchone()
            )
        if self.config.valid and who.phase == "live":
            try:
                self.ledger.commit(_turn_ended(who))
            except Exception as exc:  # observation only; never block on it
                print(f"tsw guard: turn_ended not recorded: {exc}", file=sys.stderr)
            self._record_via(who)
        if row is not None and row["substate"] == "reviewing" and not again:
            return {
                "decision": "block",
                "reason": "评审进行中：再次调用 review_run 完成这一轮"
                "（或用 review_complete / review_fail 记录结果）后再结束。",
            }
        return None

    def _turn_file(self, who: Identity) -> Path:
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(who.session_id or "none"))
        return self.home.cache_dir / TURNS_DIR / f"{name}.json"

    def _prompt_id(self) -> str | None:
        value = self.payload.get("prompt_id")
        return value if isinstance(value, str) and value else None

    def _mark_turn(self, who: Identity, mark: Mapping[str, Any]) -> None:
        """Remember what ``UserPromptSubmit`` saw of the current turn (``Stop`` does not see the
        prompt): for the orchestrator whether it is the user's own, for a worker the message it
        recorded; both with the turn's ``prompt_id``. A cache file, not a ledger event: it only
        steers what the end of this turn does."""
        path = self._turn_file(who)
        data = {**mark, "prompt_id": self._prompt_id(), "at": utc_now()}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(data).encode("utf-8"))
        except OSError as exc:  # a missed mark only skips a reminder or a note
            print(f"tsw guard: turn not recorded: {exc}", file=sys.stderr)

    def _note_prompt(
        self,
        who: Identity,
        prompt: str,
        recorded: Mapping[str, Any] | None,
        *,
        user_turn: bool | None = None,
    ) -> None:
        """Add a prompt the hook saw to the turn's mark, for Stop to look up in order: a
        worker's with the message it recorded (None for an injected one it did not record), the
        orchestrator's with whether it is the user's own words (``user_turn``)."""
        path = self._turn_file(who)
        try:
            mark: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mark = None
        kept = cast("dict[str, Any]", mark) if isinstance(mark, dict) else {}
        earlier: Any = kept.get("prompts")
        seen = cast("list[Any]", earlier) if isinstance(earlier, list) else []
        if not seen and "user_turn" in kept:
            # A mark written before T343 holds one judgment for the turn: keep it as the first
            # prompt, so a message injected now does not take its place (PR #87 review).
            seen = [{"user_turn": kept["user_turn"], "prompt_id": kept.get("prompt_id")}]
        note: dict[str, Any] = {
            "prompt": user_words(prompt),
            "message_id": recorded["message_id"] if recorded else None,
            "prompt_id": self._prompt_id(),
        }
        if user_turn is not None:
            note = {"user_turn": user_turn, "prompt_id": note["prompt_id"]}
        # ``turn`` and ``upto``: what the last Stop read (see _record_via).
        last = {k: kept[k] for k in ("turn", "upto") if k in kept}
        self._mark_turn(who, {**last, "prompts": [*seen, note]})

    def _take_turn(self, who: Identity) -> dict[str, Any]:
        """What was marked for the turn that is ending (empty when nothing was); the mark is used
        up either way, so a later turn the hook did not see (no ``UserPromptSubmit``) never
        counts as the user's or gets another turn's message."""
        path = self._turn_file(who)
        try:
            mark: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        with contextlib.suppress(OSError):
            path.unlink()
        return cast("dict[str, Any]", mark) if isinstance(mark, dict) else {}

    def _start_origin(self, turn: Mapping[str, Any]) -> dict[str, Any] | None:
        """Where the message that began the turn ending now came from, as the host recorded it:
        read from the transcript at Stop, once the entry is written (CC001 §6.1). Messages
        injected later in the turn are attachments, not the turn's start, so they never change
        it. None when it cannot be read."""
        try:
            return prompt_origin(
                self.payload.get("transcript_path"),
                self._prompt_id() or self._first_note(turn).get("prompt_id"),
            )
        except Exception:  # never block the end of the turn on it
            return None

    def _began_with_user(self, turn: Mapping[str, Any]) -> bool:
        """What the hook saw of the turn's first message: whether it was the user's own words
        (CC008 CC-S6); False when the hook saw no message of this turn."""
        return bool(self._first_note(turn).get("user_turn"))

    def _first_note(self, turn: Mapping[str, Any]) -> dict[str, Any]:
        """The first prompt the hook noted for the turn ending now: the first with Stop's
        ``prompt_id`` (one without an id may be it too). Prompts left by a turn that never
        reached Stop carry another id and are passed over."""
        listed: Any = turn.get("prompts")
        notes = (
            [cast("dict[str, Any]", n) for n in cast("list[Any]", listed) if isinstance(n, dict)]
            if isinstance(listed, list)
            else []
        )
        if not notes and "user_turn" in turn:
            notes = [dict(turn)]  # a mark written before T343: one judgment for the turn
        stop_id = self._prompt_id()
        for note in notes:
            if stop_id is None or note.get("prompt_id") in (None, stop_id):
                return note
        return {}

    def _record_via(self, who: Identity) -> None:
        """Messages recorded in the turn ending now that came through workdeck: say so
        (``input.session_message_via``, DN006 §8.11).

        The turn is Stop's ``prompt_id``. The mark keeps the prompts the hook saw, in order, and
        stays after Stop: a Stop that is blocked continues the same turn, and messages injected
        after it still pair with that turn's entries (review r4 F4). The next turn's Stop drops
        the prompts an earlier turn's Stop already read (``upto`` of ``turn``).
        """
        path = self._turn_file(who)
        try:
            mark: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        turn_id = self._prompt_id()
        listed: Any = mark.get("prompts") if isinstance(mark, dict) else None
        if not isinstance(listed, list) or turn_id is None or not who.task_id:
            with contextlib.suppress(OSError):
                path.unlink()
            return
        kept = cast("dict[str, Any]", mark)
        seen = [cast("dict[str, Any]", n) for n in cast("list[Any]", listed) if isinstance(n, dict)]
        upto = kept.get("upto")
        if kept.get("turn") != turn_id and isinstance(upto, int) and upto > 0:
            seen = seen[upto:]  # an earlier turn's, already read at its Stop
        # The prompt that began this turn carries its prompt_id; any before it are left by a turn
        # that never reached Stop and are not this turn's (review r5 F5).
        while seen and seen[0].get("prompt_id") != turn_id:
            seen = seen[1:]
        self._mark_turn(who, {"turn": turn_id, "upto": len(seen), "prompts": seen})
        if not seen:
            return
        task_id = who.task_id
        try:
            origins = turn_origins(
                self.payload.get("transcript_path"),
                turn_id,
                [str(n.get("prompt") or "") for n in seen],
            )
        except Exception:  # a note only; never block the end of the turn
            return
        notes: list[tuple[str, str, str | None]] = []
        for note, origin in zip(seen, origins, strict=True):
            message_id, channel = note.get("message_id"), origin_via(origin)
            if isinstance(message_id, str) and message_id and channel is not None:
                prompt_id = note.get("prompt_id")
                notes.append(
                    (message_id, channel, prompt_id if isinstance(prompt_id, str) else None)
                )
        if not notes:
            return

        def build(ctx: CommitContext) -> list[EventDraft]:
            drafts = [
                session_message_via(ctx.conn, task_id, message_id, channel, prompt_id)
                for message_id, channel, prompt_id in notes
            ]
            return [d for d in drafts if d is not None]

        try:
            self.ledger.commit(
                Command(
                    actor={"role": "user", "session_id": who.session_id, "via": "Stop"},
                    input={"op": "session_message_via", "messages": [n[0] for n in notes]},
                    build=build,
                )
            )
        except Exception as exc:  # a note only; never block on it
            print(f"tsw guard: message source not recorded: {exc}", file=sys.stderr)

    def _may_dispatch(self, conn: sqlite3.Connection, who: Identity) -> bool:
        """No other session holds a valid scheduling lease (G-LEASE would refuse a prestart),
        and this session has not given the lease up (it does not take it back by itself)."""
        if lease.stood_down(conn, who.session_id) is not None:
            return False
        held = lease.lease_row(conn)
        if held is None or lease.is_expired(held, utc_now()):
            return True
        return held["holder_session"] == who.session_id and held["machine"] == self.machine

    def _returns_to_root(self, command: str, who: Identity) -> bool:
        """A bare ``cd`` into a writable root is how a drifted worker gets back."""
        segments = shell.split(command)
        if len(segments) != 1 or segments[0].redirects:
            return False
        words = segments[0].words
        if len(words) != 2 or shell.program_name(words[0]) not in shell.CHDIR:
            return False
        target = shell.resolve(words[1], self.cwd)
        return target is not None and any(within(target, r) for r in who.writable_roots)

    def _grants(self, task_id: str, attempt_id: str | None) -> tuple[RepoGrant, ...]:
        """Push, PR and merge authorization in each of the task's repositories, its own first,
        then its extra repositories (DN002 §5.10, T381) with their worktrees in the attempt's
        execution directory."""
        with self.ledger.view() as conn:
            row = row_dict(
                conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            )
            place = conn.execute(
                "SELECT workdir FROM attempts WHERE task_id = ? AND attempt = ?",
                (task_id, attempt_id or ""),
            ).fetchone()
        if row is None:
            return (RepoGrant(repo_id=""),)
        workdir = (
            workdir_path(self.home, str(place["workdir"]))
            if place is not None and place["workdir"]
            else None
        )
        own = resolve_repository(self.config, str(row["repo"]))
        grants = [self._grant(own, merge=merge_authorized(self.config, row))]
        for name in extra_repo_ids(row):
            repo = resolve_repository(self.config, name)
            if repo is None:
                continue
            grant = self._grant(repo, merge=bool(repo_delivery(self.config, repo).get("merge")))
            worktree = workdir / repo if workdir is not None else None
            grants.append(dataclasses.replace(grant, worktree=worktree))
        return tuple(grants)

    def _grant(self, repo: str | None, *, merge: bool) -> RepoGrant:
        if repo is None:
            return RepoGrant(repo_id="")
        delivery = repo_delivery(self.config, repo)
        repositories: dict[str, Any] = self.config.get("repositories", {}) or {}
        entry: Any = repositories.get(repo) or {}
        slug = entry.get("repository") if isinstance(entry, dict) else None
        host = entry.get("host") if isinstance(entry, dict) else None
        return RepoGrant(
            repo_id=repo,
            push=bool(delivery.get("push")),
            create_pr=bool(delivery.get("create_pr")),
            merge=merge,
            repository=slug if isinstance(slug, str) else None,
            host=host if isinstance(host, str) else None,
        )


def _bound_name(who: Identity) -> str:
    """How a revoked session's binding is named: an attempt or a routine generation."""
    return f"attempt {who.task_id}/{who.attempt}" if who.task_id else f"例行会话 {who.attempt}"


def _turn_ended(who: Identity) -> Command:
    def build(ctx: CommitContext) -> list[EventDraft]:
        return [
            EventDraft(
                type="worker.turn_ended",
                task_id=who.task_id,
                attempt=who.attempt,
                data={"attempt": who.attempt},
            )
        ]

    return Command(
        actor={"role": "worker", "session_id": who.session_id},
        input={"op": "turn_ended"},
        build=build,
    )


def host_env(env: Mapping[str, str], payload: Any, host: str | None) -> dict[str, str]:
    """The environment a hook resolves its session from.

    Without ``host`` (Claude Code) it is the process's own. ``codex`` (CX006 §4.2): the session
    is the payload's ``session_id``, the thread id; the process inherits Codex's environment,
    which carries ``CLAUDE_CODE_HOST_SESSION_ID`` when Codex was started from a Claude session,
    so that variable is ignored.
    """
    found = dict(env)
    if host != "codex":
        return found
    found.pop(SESSION_ENV, None)
    found[HOST_ENV] = "codex"
    fields = cast("dict[str, Any]", payload) if isinstance(payload, dict) else {}
    session = fields.get("session_id")
    if isinstance(session, str) and session.strip() and len(session) <= 128:
        found[SESSION_ENV] = session.strip()
    return found


def run(event: str, home: Home, env: Mapping[str, str], stdin: str, host: str | None = None) -> str:
    """Run one hook; returns what to print on stdout (possibly empty). ``host`` is the host
    that runs the hooks when it is not Claude Code (``codex``, CX006 §4)."""
    try:
        payload = json.loads(stdin) if stdin.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    try:
        output = Guard(home, host_env(env, payload, host), payload).run(event)
    except Exception as exc:  # a broken hook must not break the session
        print(f"tsw guard {event}: {exc}", file=sys.stderr)
        return ""
    return "" if output is None else json.dumps(output, ensure_ascii=False)
