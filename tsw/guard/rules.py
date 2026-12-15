# JSON payloads from the host are walked generically; unknown-type reports carry no signal.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""The guard rules (DN011 §3, DN008, CC008) on neutral hook events (DN049 §3.4).

Hooks are the enforced boundary; skills and the main session's instructions only describe the
workflow. A host's hook codec (``HookCodec``) turns its hook input into a
:class:`~tsw.guard.actions.HookEvent`; :class:`Rules` decides on it and returns a
:class:`~tsw.guard.actions.Decision` (None to allow), which the codec writes in the host's
format. The rules never see a host's tool or event names; what they tell the model names the
host's tools through its vocabulary (:func:`w`). A hook never crashes the session: the entry
(:func:`tsw.host.guard.run`) allows the action on any failure and reports the error on stderr.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw import lease
from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig, lease_minutes, load_config, resolve_repository
from tsw.errors import TswError
from tsw.events import EventDraft, utc_now
from tsw.guard.actions import Decision, HookEvent, ToolCall
from tsw.home import Home, workdir_path
from tsw.host import auto_update, shell
from tsw.host import binding as binding_mod
from tsw.host import inbox as inbox_mod
from tsw.host.dashboard_service import SECRET_DIR
from tsw.host.identity import (
    HOST_CLI_COMMANDS,
    MAIN_SESSION_CLI_COMMANDS,
    SESSION_ENV,
    SETUP_CLI_COMMANDS,
    Identity,
    resolve,
    within,
)
from tsw.host.stage_file import is_safe_subpath
from tsw.ledger import Ledger
from tsw.machine import routine as routine_mod
from tsw.machine import session_titles as session_titles_mod
from tsw.machine import spares as spares_mod
from tsw.machine.ask_user import (
    dashboard_accept,
    dashboard_task,
    dashboard_task_words,
    handoff_due,
    is_automated,
    quick_question,
    session_message,
    session_message_via,
    user_words,
)
from tsw.machine.guards import extra_repo_ids, merge_authorized, repo_delivery
from tsw.machine.model import row_dict
from tsw.plugins import registry
from tsw.plugins.api import HostIntegration, HostVocabulary
from tsw.plugins.catalog import SESSIONS
from tsw.plugins.words import current as current_host
from tsw.plugins.words import using, w
from tsw.review.run import read_job
from tsw.roles import RENDERED_DIR, WORKER, reread_notice
from tsw.storage.fs import atomic_write

SESSION_ACTIONS = {"title": "改标题", "archive": "归档"}  # DN037
# The tag every scheduled prompt of a session carries.
SCHEDULED_TAG = "<scheduled-task"


def workdeck_turn(vocabulary: HostVocabulary | None = None) -> str:
    """When Stop cannot read the turn's source from the transcript, a turn begun by a message the
    user sent through workdeck looks like one the user typed in the app; only the latter may
    create sessions (CC018 §1). Said only then: a turn the transcript shows the user typed needs
    no such warning."""
    word = (vocabulary or current_host().vocabulary()).word("start_session")
    return (
        "这一轮若由 workdeck 发来的消息开始（没有 <cross-session-message> 包装的会话间消息），"
        f"宿主不允许创建会话：不要调用 {word}，说明原因后直接结束，"
        "等用户下一次在 app 中说话时再做。"
    )


# Under the data directory's cache/: what UserPromptSubmit saw of each session's current turn, in
# order (the orchestrator's: whether each prompt is the user's; a worker's: the message it
# recorded), with each ``prompt_id``, so Stop can read where the turn's messages came from
# (CC018 §1).
TURNS_DIR = "turns"
# Why a spare session is to be retired (DN038), as the Stop reminder says it. A process that
# is not running is no reason (T380): the session is checked instead (spares.verify).
SPARE_REASONS = {
    "age": "建立超过 scheduling.spare.max_age_hours",
    "surplus": "超出 scheduling.spare.count",
    "disabled": "备用会话池已关闭",
}
# The reminder for a quick question in the main session (DN017, T397): only a reminder, no
# tool is refused, since the user's consent to a task comes in a later message.
QUICK_NOTE = (
    "用户的话以 qq: 开头，是快速提问（tsw-orchestrate skill“以 qq: 开头的快速提问”，DN017）："
    "尽量在本会话内回答（可以读账本与任务、检索历史、读文件与代码、查外部资料）；不 "
    "task_register、不 follow_up_convert、不为回答它而派发。确实需要任务时，先说明理由与打算"
    "登记的任务，问用户，用户明确同意后才登记。消息中明确的决定（验收或退回、取消、暂停与恢复、"
    "答复转交来的问题、授权、需求变更）照常处理，看不清时问用户；每轮结束前的义务（处理回传、"
    "预启动、补备用会话池等）照常，先回答问题再做。"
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


def touches_secret(call: ToolCall) -> bool:
    """Whether a tool call reaches into the Dashboard token folder (CC008 CC-B12, T283).

    File tools: a path the call names (and a file search's pattern) with the folder as one of its
    parts. Shell tools: a word that is a path into the folder (it contains the folder name and a
    path separator); a word merely naming it, such as a search term, is not refused.
    """
    marker = SECRET_DIR.lower()
    if call.kind == "run":
        for word in _command_words(call.command or ""):
            lowered = word.lower()
            if marker in lowered and ("/" in word or "\\" in word):
                return True
        return False
    values = [*call.paths, *([call.pattern] if call.pattern else [])]
    for value in values:
        if value:
            parts = [part.lower() for part in value.replace("\\", "/").split("/")]
            if marker in parts:
                return True
    return False


def deny(event: str, reason: str) -> Decision:
    del event  # the codec names the host's event
    return Decision("deny", reason)


def context(event: str, text: str) -> Decision:
    del event
    return Decision("context", text)


def block(reason: str) -> Decision:
    """A Stop that continues the turn with ``reason``."""
    return Decision("block", reason)


# ---------------------------------------------------------------------- pure rules


SETTINGS = "claude-settings"  # the key of the host's own settings files in owned_top


def owned_top(home: Home, path: Path) -> str | None:
    """The tsw-owned top-level directory of the data directory that ``path`` is in, if any
    (``claude-settings`` for the host's settings files tsw generates, which no session may
    change: ``HostIntegration.owned_file``)."""
    if current_host().owned_file(home, path) is not None:
        return SETTINGS
    return next((top for top in TSW_OWNED if within(path, home.root / top)), None)


def owned_reason(top: str) -> str:
    if top == SETTINGS:
        return w("settings_reason")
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
    session's prompt (``roles/worker.md``, DN012 §2); this text points there instead of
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


# The SessionStart sources after which a session's context no longer holds its first prompt
# (DN012 §2, T409): the host compacted it into a summary, or cleared it. ``resume`` restores
# the context the session had, ``startup`` begins with the prompt.
CONTEXT_LOST = {"compact": "上下文刚被压缩", "clear": "上下文刚被清空"}


def context_lost_text(source: str, who: Identity, home: Home) -> str | None:
    """What a worker is told on top of ``worker_start_text`` when its session starts again
    after its context was compacted or cleared: read the instructions and the brief in full
    again (DN012 §2, T409); None for any other start."""
    why = CONTEXT_LOST.get(source)
    if why is None:
        return None
    copy = home.root / RENDERED_DIR / WORKER
    brief = f"与任务书 {who.brief_path}（数据目录 {home.root} 中）" if who.brief_path else ""
    return (
        f"{why}（{source}）：worker 说明与任务书的细则可能已不在上下文中。继续之前先完整阅读 "
        f"{copy}{brief}，以它们为准（与上下文中的摘要不同时，以文件为准），再继续本任务的工作。"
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
    """``--archive`` or an abbreviation argparse would take for it (``--arch``), among the
    arguments tsw itself gets (:func:`tsw_cli_args`: an interpreter's ``--`` is not tsw's)."""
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
    session_files_dir: Path | None = None,
    orchestrator: bool = False,
    grants: Sequence[RepoGrant] | None = None,
) -> str | None:
    """Why a shell command is refused, or None (best effort: see :mod:`tsw.host.shell`).

    ``orchestrator``: the main session, which may also run the commands that update the host
    (``host render``, T282); the user's confirmation is the tsw-orchestrate skill's business.

    ``grants``: the worker's task's repositories, its own first (DN039 §1, T381); without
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
            if session_files_dir is not None and is_safe_subpath(
                path, session_files_dir, check_root_ancestors=2
            ):
                continue
            return f"只能写入本任务的可写路径（{path} 不在其中）"
    for program in facts.programs:
        cli = tsw_cli_command(program)
        if cli == "guard":
            # Hooks are run by the host, never from a session's shell: a hook records the user's
            # own words (DN016 §2), so running it by hand would let a session invent them.
            return "hook 入口只由宿主调用，会话中不能运行 tsw guard"
        if cli in SETUP_CLI_COMMANDS:
            if not orchestrator:
                # Workers and the routine session must not install or update the host (DN009 §8,
                # CC008 §5.7); unrelated sessions never get here (no tsw hooks).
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
            # (DN042, T379). The command refuses itself in a host session too; the hook
            # refuses it first, whatever the session (T371).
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
    """One repository of a worker's task and what the worker may do in it (DN002 §3.6, DN039 §1).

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
    is inside its worktree, the task's own otherwise (DN039 §1)."""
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
    """Why a worker's ``gh`` merge is refused (decision 0003, DN002 §3.6, DN039 §1): no repository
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


# The rules' handler of each neutral hook kind.
HANDLERS = {
    "session_start": "on_session_start",
    "pre_tool": "on_pre_tool",
    "post_tool": "on_post_tool",
    "prompt": "on_prompt",
    "stop": "on_stop",
}


class Rules:
    """The rules on one hook event of one session (DN049 §3.4)."""

    def __init__(
        self, home: Home, env: Mapping[str, str], host: HostIntegration | None = None
    ) -> None:
        self.home = home
        self.env = env
        self.host = host or registry.host()
        self.hook = HookEvent(kind="other", name="", cwd=Path())
        self.cwd = Path()
        self.machine = lease.this_machine()
        self.config: EffectiveConfig = load_config(home)
        self.ledger = Ledger(home, machine=self.machine)

    def identity(self) -> Identity:
        env = self.env
        if self.hook.session_id:
            # The host names the session in the hook input (DN049 §3.3), not the environment.
            env = {**env, SESSION_ENV: self.hook.session_id}
        with self.ledger.view() as conn:
            return resolve(conn, self.home, env, self.cwd)

    def run(self, hook: HookEvent) -> Decision | None:
        """The decision on ``hook``; None allows it with nothing to add."""
        self.hook, self.cwd = hook, hook.cwd
        with using(self.host):
            return self._run(hook.kind)

    def _name_binding(self, who: Identity) -> Identity:
        """A host whose session-start hook sees the first prompt: a binding mark in it ties the
        session to its attempt or routine generation before its first tool call (DN049 §3.3),
        so a session started in the data directory is not taken for the main session. Only a
        session no role claims yet, or one resolved as the main session that does not hold the
        scheduling lease."""
        mark = binding_mod.find(self.hook.prompt)
        if mark is None or who.session_id is None or who.role not in ("none", "orchestrator"):
            return who
        if who.role == "orchestrator":
            with self.ledger.view() as conn:
                if lease.orchestrator_session(conn) == who.session_id:
                    return who
        try:
            binding_mod.name(self.ledger, who.session_id, mark, self.hook.name)
        except TswError as exc:  # a mark that is not ours: the session is whoever it was
            print(f"tsw guard: binding not recorded: {exc}", file=sys.stderr)
            return who
        return self.identity()

    def _writes(self) -> bool:
        """A tool call a session that may not act yet (pending, revoked, routine) is refused."""
        call = self.hook.tool
        return call is not None and call.writes

    def _run(self, event: str) -> Decision | None:
        who = self.identity()
        if event == "session_start" and who.session_id and not who.pending:
            who = self._name_binding(who)
        if who.role == "spare" or (who.pending and who.pending_role == "spare"):
            return self._spare(event, who)
        if who.role == "none":
            if who.pending and who.pending_role == "routine":
                if event == "session_start":
                    return context(
                        "SessionStart",
                        "这个会话正在作为 TaskSteward 的例行会话创建，主会话随后会完成绑定。"
                        "先调用 whoami：role 为 routine 时调用 routine_board 开始；仍未绑定"
                        "（pending）时结束这一轮，主会话完成绑定后会发消息通知你。",
                    )
                if event == "pre_tool" and self._writes():
                    return deny("PreToolUse", "CC-B10 例行会话还没有绑定：等主会话完成绑定后再操作")
                return None
            if who.pending and event == "session_start":
                return context(
                    "SessionStart",
                    f"这个会话正在为 TaskSteward 任务 {who.task_id}（attempt {who.attempt}）创建，"
                    "主会话随后会完成绑定。先调用 whoami：role 为 worker 且 phase 为 live 时"
                    "按任务书开始工作；phase 为 standby 时是预启动的待命会话，可以先阅读任务书，"
                    "但不开始工作，结束这一轮，等主会话派发后发来的消息；仍未绑定（pending）时"
                    "结束这一轮，主会话完成绑定后会发消息通知你。",
                )
            if who.pending and event == "pre_tool" and self._writes():
                return deny(
                    "PreToolUse",
                    "本会话还没有绑定到 attempt：等主会话完成绑定、whoami 返回 worker 后再操作",
                )
            return None
        if who.role == "revoked" and event not in ("session_start", "pre_tool"):
            return None
        handler = getattr(self, HANDLERS.get(event, ""), None)
        return None if handler is None else handler(who)

    def _spare(self, event: str, who: Identity) -> Decision | None:
        """A session of the spare pool before it is claimed (DN038, CC038)."""
        if event == "session_start":
            return context(
                "SessionStart",
                f"你是 TaskSteward 的备用会话 {who.spare_id}，不绑定任何任务：现在只回复“备用会话"
                "就绪”后结束这一轮。之后的第一条消息决定用途（见本会话的提示语）。",
            )
        if event == "pre_tool":
            if self._writes():
                # CC-B10: nothing is done before the session is claimed.
                return deny(
                    "PreToolUse",
                    "CC-B10 备用会话还没有被认领：现在只回复“备用会话就绪”，等第一条消息",
                )
            return None
        if event == "prompt" and not who.pending and who.session_id:
            prompt = self.hook.prompt or ""
            if is_automated(prompt):
                return None  # its first prompt, or another session's message: not the user's
            session_id = who.session_id

            def build(ctx: CommitContext) -> list[EventDraft]:
                return spares_mod.direct_claim(ctx.conn, session_id)

            try:
                self.ledger.commit(
                    Command(
                        actor={"role": "user", "session_id": session_id, "via": self.hook.name},
                        input={"op": "spare_direct_claim"},
                        build=build,
                    )
                )
            except Exception as exc:  # recording must never block the user's message
                print(f"tsw guard: spare claim not recorded: {exc}", file=sys.stderr)
            return context(
                "UserPromptSubmit",
                "这条消息是用户发来的（不是主会话的派发）：本会话从现在起是用户的普通对话，不是 "
                f"TaskSteward 的 worker。按会话提示语先用 {w('set_title')} "
                f"（session_id 为 {session_id}）把标题改成这条消息的简短概括，再照常回答。",
            )
        return None

    def _moved_notice(self, who: Identity) -> str | None:
        """A claimed spare session's message that came before its move took effect (DN038)."""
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

    def on_session_start(self, who: Identity) -> Decision:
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
                f"任务（arm：有 replace 时先 {w('timer_delete')}，再 {w('timer_create')}，recurri"
                "ng: true，cron 与 "
                "prompt 原样，然后 routine_armed 登记），逐行执行 jobs（有 fetch 的先按 tool 与 "
                "arguments 取数，再调用 routine_run：参数为该行的 run（没有 run 时为 job_id），"
                "不用传 fetched，取到的结果由 tsw 的 hook 记下；工具报错或返回错误时 fetched 为它"
                "返回的原文，照样 routine_run；没有 fetch 的直接 routine_run）。每次 routine_run "
                f"之后：forward.send 为 true 时用 {w('send_message')} 把 message "
                "原样发给 session_id（主会话，或 chat-watch 的 worker 会话），发送失败且 forward "
                "带 fallback 时把 fallback.message 原样发给 fallback.session_id；"
                "返回 next 时按 next 的 tool 与 arguments 取数，再用 "
                "next.run 调用 routine_run，直到不再返回 next（不管多少次，一次一步；"
                "读哪一页、哪些消息由 tsw 决定，不要自己转抄、截断或合并）。"
                + (
                    "有 disarm 时（关闭了例行会话）按它的 do 做："
                    f"{w('timer_delete')} 删除 job_ref，"
                    "再 routine_disarmed 登记，按结果的 forward 把消息发给主会话，不执行例行项。"
                    "有 clear_context 时最后调用 "
                    f'{w("clear_session")}(session_id="self")。'
                    if routine_mod.can_clear(self.config)
                    else "有 disarm 时（关闭了例行会话，或上下文到期要换代：本宿主不能清空会话）"
                    f"按它的 do 做：{w('timer_delete')} 删除 job_ref，再 routine_disarmed 登记，"
                    "按结果的 forward 把消息发给主会话，不执行例行项。"
                )
                + "不作任何判断，不改文件、不运行命令、不建会话；遇到问题发消息告诉主会话"
                "（routine_board 的 orchestrator_session：当前持有调度租约的主会话）。",
            )
        if who.role == "worker":
            # Checked (and the version given recorded) even when the context was lost: the full
            # re-read asked for then includes the newest version, so only one of them is said.
            notice = self._instructions_notice(who)
            text = worker_start_text(who, self.home)
            extra = context_lost_text(self.hook.source, who, self.home) or notice
            return context("SessionStart", f"{text}{extra}" if extra else text)
        lines = [f"你是 TaskSteward 主会话（数据目录 {self.home.root}）。"]
        with self.ledger.view() as conn:
            stood = lease.stood_down(conn, who.session_id)
            holder = lease.orchestrator_session(conn)
        if stood is not None:
            # A session that gave the lease up does not take it back by itself (DN010 §4).
            via = "被接管" if stood.get("via") == "takeover" else "让出"
            now_held = f"现在由 {holder} 持有" if holder else "现在没有主会话持有"
            lines.append(
                f"本会话已于 {stood.get('stood_down_at')} {via}调度租约（{now_held}），只读运行："
                "不派发、不验收、不处理回传，也不自动领回。只有用户在本会话中要求本会话重新担任"
                "主会话时才调用 lease_acquire。"
            )
            stale = self.host.session_notice(self.env)
            if stale:
                lines.append(stale)
            return context("SessionStart", "".join(lines))
        held = False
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
            held = True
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
            lines.append(f"attention：{summary}。按 tsw-orchestrate skill 处理。")
        # The update on closing Claude app, told once to the session holding the lease (DN033,
        # T398).
        told = auto_update.notice(self.home) if held else None
        if told:
            lines.append(told)
        stale = self.host.session_notice(self.env)
        if stale:
            lines.append(stale)
        return context("SessionStart", "".join(lines))

    def on_pre_tool(self, who: Identity) -> Decision | None:
        call = self.hook.tool
        if call is None:
            return None
        if touches_secret(call):
            return deny("PreToolUse", SECRET_REASON)
        if who.role == "orchestrator" and call.kind == "ask_user":
            return deny(
                "PreToolUse",
                "CC-B15 主会话的原生 ask_user 会阻塞跨会话消息处理，不要重试。"
                "短选项可用 tsw-present_question 展示，再用普通回复写出问题与选项并结束本轮。"
                "等用户明确回复后再执行需要确认的操作。",
            )
        if call.kind == "answer_peer_input" and who.role in (
            "orchestrator",
            "worker",
            "routine",
            "revoked",
        ):
            # CC-B13 (CP008 §3, CP016 §3.3): never answer another session's native ask_user box.
            # Its postToolUse hook would record the text as the user's own input.session_message.
            return deny(
                "PreToolUse",
                "CC-B13 禁止代答其他会话的原生提问框（防止伪造用户本人来源）："
                f"主会话在授权内代答（handoff_resolve）或转达用户回复（input_resolve）后，"
                f"请用 {w('send_message')}（带 interrupt: true）打断等待并送达结果",
            )
        if who.role == "revoked":
            if call.writes:
                return deny(
                    "PreToolUse",
                    f"本会话绑定的 {_bound_name(who)} 已{who.phase}，不能再写入；请回到主会话",
                )
            return None
        if who.role == "routine" and (call.writes or call.kind == "ask_user"):
            # CC-B11 (CC008 §3, CP008 §3): the routine session runs the routine board and nothing
            # else, including never prompting the user with a native question box.
            return deny(
                "PreToolUse",
                "CC-B11 例行会话只执行例行表（routine_board）中的例行项：不编辑文件、不运行命令、"
                "不建会话、不向用户弹提问框；其余事项发消息交主会话。确属需要时请用户自己执行",
            )
        if who.role == "worker" and call.kind == "create_pr":
            # CC-B14 (CP008 §3, DN049 §10): built-in create_pull_request overwrites the worker
            # session title with the PR title and bypasses gh-account / delivery.create_pr checks.
            return deny(
                "PreToolUse",
                "CC-B14 worker 不调用内置 create_pull_request（会自动覆盖会话标题并绕过仓库授权"
                "与账号选择）：请用 PowerShell 运行 gh pr create（按 gh-account 核对账号，"
                "受 CC-B5 校验且保持会话标题不变）",
            )
        checked = call.kind == "run" and call.check_command
        if who.role == "worker" and not who.cwd_consistent and (call.kind == "write" or checked):
            command = (call.command or "") if checked else ""
            if not self._returns_to_root(command, who):
                return deny(
                    "PreToolUse",
                    "会话目录与 attempt 的执行目录不一致，先 cd 回执行目录："
                    f"{'、'.join(str(p) for p in who.writable_roots)}",
                )
        if call.kind == "write":
            # Every file the call writes: the one named, and the further ones a patch changes.
            for written in (call.target or "", *call.targets):
                problem = self._write_problem(who, Path(written))
                if problem is not None:
                    return deny("PreToolUse", problem)
            return None
        if checked:
            grants: tuple[RepoGrant, ...] = (RepoGrant(repo_id=""),)
            if who.role == "worker" and who.task_id:
                grants = self._grants(who.task_id, who.attempt)
            problem = bash_problem(
                call.command or "",
                home=self.home,
                push_allowed=False,
                pr_allowed=False,
                grants=grants,
                worker=who.role == "worker",
                orchestrator=who.role == "orchestrator",
                cwd=self.cwd,
                writable_roots=who.writable_roots if who.role == "worker" else None,
                session_files_dir=self._session_files_dir(who),
            )
            return None if problem is None else deny("PreToolUse", problem)
        if call.kind == "timer" and who.role in ("worker", "orchestrator", "routine"):
            # A scheduled prompt reaches the session like a user's message. Untagged, a worker's
            # would be recorded as the user's answer (found by the live host-e2e scenario,
            # DN016 §2), and the orchestrator's would count as the user's turn, where the Stop
            # hook asks for prestarts that cannot be made (CC008 CC-S6).
            if self.host.capabilities().timer_marked:
                # The host marks what its timers send (CP008 §3): the tag is not needed, and a
                # worker's waking is the orchestrator's and the routine session's to do.
                if who.role == "worker":
                    return deny(
                        "PreToolUse",
                        "CC-B8 worker 不设定时：等待用户或其他会话时结束这一轮，由主会话与例行会话"
                        "负责唤醒（会话内问题超时由例行会话转交，Teams 中的回复用 chat_watch_add）",
                    )
                return None
            prompt = call.prompt or ""
            if not prompt.lstrip().startswith(SCHEDULED_TAG):
                return deny(
                    "PreToolUse",
                    f"定时提示必须以 {SCHEDULED_TAG}> 开头（以 </scheduled-task> 结束），"
                    "这样它不会被当成用户本人的消息",
                )
            return None
        if call.kind == "start_session" and who.role == "orchestrator":
            if same_dir(call.cwd or "", self.home.root):
                # A successor main session (CC030 §1.4, T283): opened in the data directory it
                # resolves as the orchestrator, and the scheduling lease keeps one writer.
                return None
            if call.project is not None:
                return self._successor_problem(call.project)
            name = call.name or ""
            with self.ledger.view() as conn:
                row = conn.execute(
                    "SELECT 1 FROM attempts WHERE phase = 'starting' AND generation_valid = 1 "
                    "AND session_name = ?",
                    (name,),
                ).fetchone()
                newest = routine_mod.latest(conn)
                # A spare session spare_start recorded and not made yet (DN038).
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

    def _successor_problem(self, project: str) -> Decision | None:
        """A successor main session in a host that starts sessions in projects: allowed only in
        the data directory's own project, ``control.host_project`` (CC-B9, DN003 §3.5b, T423)."""
        home_project = str(self.config.get("control.host_project") or "")
        if home_project and project == home_project:
            return None
        get = w("get_session_short")
        register = (
            f"先用 {get}(<本会话 ID>) 读出 project_id，核对 path 是数据目录 {self.home.root}，再用 "
            "config_change 把它写入 control.host_project，然后重新创建"
        )
        if not home_project:
            return deny(
                "PreToolUse",
                "CC-B9 接班主会话只能建在数据目录的项目中，而 control.host_project 还没有登记："
                + register,
            )
        return deny(
            "PreToolUse",
            f"CC-B9 接班主会话只能建在数据目录的项目（control.host_project：{home_project}）中，"
            f"project_id {project} 不是它；登记的项目不对时{register}",
        )

    def _session_files_dir(self, who: Identity) -> Path | None:
        """This worker's own session ``files/`` directory when the host enables it (CP029 §2)."""
        if who.role != "worker" or not self.host.capabilities().session_files:
            return None
        return self.host.session_files_dir(who.session_id, self.env)

    def _write_problem(self, who: Identity, target: Path) -> str | None:
        """Why writing ``target`` is refused, if it is (CC008 CC-B1, CC-B2, CP008 §3)."""
        if not target.is_absolute():
            target = self.cwd / target
        top = owned_top(self.home, target)
        if top is not None:
            return owned_reason(top)
        if who.role == "worker" and not any(within(target, root) for root in who.writable_roots):
            files_dir = self._session_files_dir(who)
            if files_dir is not None and is_safe_subpath(target, files_dir, check_root_ancestors=2):
                return None
            memory = current_host().memory_file(target)
            if memory is not None:
                return memory
            return f"只能写入本任务的可写路径：{'、'.join(str(p) for p in who.writable_roots)}"
        return None

    def on_post_tool(self, who: Identity) -> Decision | None:
        """Handle post-tool observations:

        - A host's native interactive ``ask_user`` box (DN049 §9, CP016 §3): record an accepted
          user answer in a live worker session as ``input.session_message`` and return its id (or
          tell the worker/orchestrator when the user declined or cancelled).
        - The routine session fetched data for a routine job: tsw keeps the tool result for
          ``routine_run``, so the session does not copy it (CC019 §2, T286).
        """
        call = self.hook.tool
        if call is None:
            return None
        if call.kind == "ask_user":
            return self._on_ask_user_post_tool(who, call)
        if who.role != "routine" or call.tool not in routine_mod.capture_tools():
            return None
        kept = routine_mod.record_fetch(
            self.home,
            self.hook.raw.get("tool_input"),
            self.hook.tool_response,
            utc_now(),
        )
        if not kept:
            return None
        return context(
            "PostToolUse",
            "tsw 已记下这次取数的结果：用 run（或 next.run）直接调用 routine_run，不用传 fetched。",
        )

    def _on_ask_user_post_tool(self, who: Identity, call: ToolCall) -> Decision | None:
        """Record or report the outcome of a host's native ``ask_user`` call (CP016 §3)."""
        text = (call.ask_text or "").strip()
        accepted = call.ask_outcome == "accept" and bool(text)
        if who.role == "worker":
            if not accepted:
                return context(
                    "PostToolUse",
                    "用户未通过原生选择框提交答复（已取消或跳过），tsw 未记录用户消息。"
                    "不得假装获得确认或自行决定：若有待答问题，请在普通回复中写出问题与选项后"
                    "直接结束本轮等待（任务仍保持 waiting_user，用户后续直接回复或超时后由"
                    "主会话接管）。",
                )
            notes: list[str] = []
            recorded = (
                self._record_answer(who, text, raw_user_text=True) if self.config.valid else None
            )
            if recorded is not None and recorded.get("request_id"):
                notes.append(
                    f"用户在原生选择框提交的答复已记录为 {recorded['message_id']}"
                    f"（问题 {recorded['request_id']}）。它回答了问题时，请在本轮用 "
                    "user_answer 引用这个编号登记答复；它修改了任务的目标、范围或验收时，"
                    "登记答复后再用 requirement_change 引用这个编号登记需求变更。"
                )
            elif recorded is not None:
                notes.append(
                    f"用户在原生选择框提交的答复已记录为 {recorded['message_id']}。"
                    "它修改了任务的目标、范围或验收时，用 requirement_change 引用这个编号登记"
                    "需求变更；要求把某些事记成 follow-up 时，用 follow_up_record 引用这个编号"
                    "记录；只是任务内澄清时不登记。"
                )
            reread = self._instructions_notice(who)
            if reread:
                notes.append(reread)
            return context("PostToolUse", "".join(notes)) if notes else None
        if who.role == "orchestrator":
            if not accepted:
                return context(
                    "PostToolUse",
                    "用户取消或跳过了原生选择框（未同意），不得据此登记任务、验收、配置变更、"
                    "偏好或执行需要用户确认的动作；请直接结束本轮或等待用户明确指示。",
                )
            ref_hint = f"，message_ref 可写 `{call.tool_call_id}`" if call.tool_call_id else ""
            return context(
                "PostToolUse",
                "用户已通过原生选择框提交答复。需要填写 user_source 时，channel 写 "
                f"main-session，text 写本次返回的实际答复内容{ref_hint}。",
            )
        return None

    def on_prompt(self, who: Identity) -> Decision | None:
        prompt = self.hook.prompt or ""
        if who.role == "orchestrator":
            # Appended, not replaced: a message injected while the turn runs fires this hook too
            # (T334 probe C1) and must not change who began the turn (CC008 CC-S6, F-T338-1).
            automated = is_automated(prompt)
            self._note_prompt(who, prompt, None, user_turn=not automated)
            words = "" if automated else user_words(prompt)
            command_id = None if automated else dashboard_task(words)
            accepted = None if automated else dashboard_accept(words)
            orch_caps = (
                SESSIONS.get(str(self.config.get("roles.orchestrator.session")))
                if self.config.valid
                else None
            )
            has_window = orch_caps is None or orch_caps.dispatch_window
            if accepted is not None:
                # The follow-up picks from the Dashboard's 验收对话框 (DN024, T376).
                task_id, command_id = accepted
                dispatch_note = (
                    "这一轮由 Dashboard 投递的这条消息开始时，不是用户在 app 中输入的，"
                    "不能新建会话，派发用待命会话或备用会话。"
                    if has_window
                    else "当前宿主任何一轮都能新建会话，"
                    "按 tsw-orchestrate skill 的“派发”一节直接创建。"
                )
                return context(
                    "UserPromptSubmit",
                    f"这是用户在 Dashboard 验收 {task_id} 时对 follow-up 的选择（command_id "
                    f"{command_id}）：按 tsw-orchestrate skill 的“Dashboard 验收对话框发来的 "
                    "follow-up 选择”处理（标记之后是用户的话；验收已由 Dashboard 记下，不要再登记；"
                    f"同一 command_id 已处理过的不再处理）。{dispatch_note}",
                )
            if command_id is None:
                return context("UserPromptSubmit", QUICK_NOTE) if quick_question(words) else None
            if quick_question(dashboard_task_words(words) or ""):
                # A quick question sent through 「新建任务」: answered, not taken in (DN017).
                return context(
                    "UserPromptSubmit",
                    f"这是用户在 Dashboard「新建任务」中写下的话（command_id {command_id}），"
                    "标记之后的原话以 qq: 开头：不按“Dashboard 发来的新建任务”受理为任务（同一 "
                    f"command_id 已回答过的不再回答）。{QUICK_NOTE}",
                )
            # A task request from the Dashboard's 「新建任务」 (DN038, T363).
            task_dispatch_note = (
                "标记不说明消息由谁输入：这一轮由 Dashboard 投递的这条消息开始时，不是用户在 app 中"
                "输入的，不能新建会话，派发用待命会话或备用会话；这一轮由用户在 app 中亲手输入开始"
                "（包括用户自己粘贴了标记，或这条消息在用户的一轮中途到达）时，这一轮仍是用户的，"
                "照常新建会话、不用备用会话。"
                if has_window
                else "当前宿主任何一轮都能新建会话，按 tsw-orchestrate skill 的“派发”一节直接创建。"
            )
            return context(
                "UserPromptSubmit",
                f"这是用户在 Dashboard「新建任务」中写下的任务请求（command_id {command_id}）："
                "按 tsw-orchestrate skill 的“Dashboard 发来的新建任务”受理（标记之后是用户原话；"
                f"同一 command_id 已受理过的不再受理）。{task_dispatch_note}",
            )
        if who.role != "worker":
            return None
        notes: list[str] = []
        recorded = self._record_answer(who, prompt) if self.config.valid else None
        # Where the message came from can be read only at Stop (CC018 §1). Every prompt of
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
        if "[report]" in prompt and not is_automated(prompt):
            notes.append(
                "用户要求回传（[report]）：先用 progress_note 记录用户决定、已做动作与影响范围，"
                f"再用 {w('send_message')} 通知主会话："
                f"{self._wake_hint()}"
            )
        return context("UserPromptSubmit", "".join(notes)) if notes else None

    def _instructions_notice(self, who: Identity) -> str | None:
        """Once per newer version: read the worker instructions again (DN012 §2)."""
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
        """Where a worker's message to the orchestrator goes: the lease holder (DN010 §3)."""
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
        return (
            f"session_id 为 {target}（当前持有调度租约的主会话，whoami 的 orchestrator_session；"
            '不要发给 "parent"）。'
        )

    def _record_answer(
        self, who: Identity, prompt: str, *, raw_user_text: bool = False
    ) -> dict[str, Any] | None:
        """Record the user's words in the worker's session (DN016 §2, DN034 §2): an
        answer to its open question or the source of a requirement change."""
        if who.phase != "live" or not who.task_id or not who.session_id:
            return None
        task_id, session_id = who.task_id, who.session_id
        out: dict[str, Any] = {}

        prompt_id = self._prompt_id()

        def build(ctx: CommitContext) -> list[EventDraft]:
            draft = session_message(
                ctx.conn,
                task_id,
                session_id,
                prompt,
                prompt_id=prompt_id,
                raw_user_text=raw_user_text,
            )
            if draft is not None:
                out.update(draft.data)
            return [] if draft is None else [draft]

        try:
            self.ledger.commit(
                Command(
                    actor={"role": "user", "session_id": session_id, "via": self.hook.name},
                    input={"op": "session_message", "prompt": prompt},
                    build=build,
                )
            )
        except Exception as exc:  # recording must never block the user's message
            print(f"tsw guard: session message not recorded: {exc}", file=sys.stderr)
            return None
        return out or None

    def on_stop(self, who: Identity) -> Decision | None:
        again = self.hook.stop_again
        if who.role == "orchestrator":
            turn = self._take_turn(who)
            if again or not self.config.valid:
                return None
            # Who began the turn: the host's record of its first message, read now that it is
            # written; what the hook saw of that message when it cannot be read (CC-S6).
            known = self.host.turns().typed_by_user(self._start_origin(turn))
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
                # The spare pool (DN038): retiring archives (any turn); adding creates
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
                    f"{w('send_message')} 给它（{routine[0].get('session_id')}）"
                    "发消息“运行 routine_board”，让它重新设定定时任务。"
                )
            if state == "attached":
                # Not limited to the user's turn: detaching creates no session (CC019 §1).
                reasons.append(
                    f"例行会话 routine-g{routine[0].get('generation')}"
                    f"（{routine[0].get('session_id')}）还挂在本会话名下（attention 的 routine 为 "
                    "attached），它每结束一轮都会唤醒你：调用 "
                    f"{w('detach_session')}(session_id=它的会话 ID)，成功后 "
                    f"routine_detached（generation: {routine[0].get('generation')}）。"
                    f"它已经分离或不是本会话启动的（{w('get_session_short')} 的 detached 为 true"
                    "，或 "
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
                        f"disarm）：用 {w('send_message')} 给它发消息“运行 "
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
                        f"{w('archive_session')}(session_id={sid}, "
                        "reason=例行会话已关闭)，成功后 routine_archived"
                        f"（generation: {gen}，result 为返回原文）。"
                        f"仍被拒时请用户在侧栏归档它，用 {w('get_session_short')} 读回后同样 rout"
                        "ine_archived"
                        "（note 写明）。"
                    )
            if sessions:
                names = "、".join(
                    f"{item['task_id']} {item['attempt']}（{SESSION_ACTIONS[item['action']]}）"
                    for item in sessions
                )
                reasons.append(
                    "有 worker 会话的标题或归档还没跟上任务状态（attention 的 sessions）："
                    f"{names}。"
                    f"按 tsw-orchestrate skill 逐个处理：{w('get_session_short')} → "
                    "session_check → 按返回改名"
                    f"（{w('set_title_short')}）或归档（{w('archive_session_short')}）→ session_r"
                    "ecord。"
                    "改名尽力而为：session_check 给出的标题原样使用，失败记 ok: false，"
                    "不在同一轮反复重试。"
                )
            if state == "rotating":
                # Not limited to the user's turn: archiving creates no session, and a host that
                # cannot clear a session can start one in any turn (DN019 §7).
                item = routine[0]
                gen, sid = item.get("generation"), item.get("session_id")
                reasons.append(
                    f"例行会话 routine-g{gen}（{sid}）上下文到期、已删除定时任务，"
                    "等待换代（attention "
                    f"的 routine 为 rotating）：{w('archive_session')}(session_id={sid})，成功后 "
                    f"routine_archived（generation: {gen}，result 为返回原文），"
                    "再按 tsw-orchestrate "
                    f"skill 启动新的例行会话：routine_start → {w('start_session')} → routine_bind。"
                )
            if state == "missing" and user_turn:
                reasons.append(
                    "这是用户的 turn：例行会话还没有启动（attention 的 routine 为 missing）。"
                    "按 tsw-orchestrate skill 启动：routine_start（user_turn: true）→"
                    f" {w('start_session')} → "
                    "routine_bind。用户关闭了例行会话时说明原因后直接结束。"
                )
            elif state == "missing" and not routine_mod.start_window(self.config):
                # A host whose sessions can be created in any turn (no dispatch window): the
                # routine session is started now, for instance after it was replaced (DN019 §8).
                reasons.append(
                    "例行会话还没有启动（attention 的 routine 为 missing）。"
                    "按 tsw-orchestrate skill "
                    f"启动：routine_start（user_turn 照实填）→ {w('start_session')} → "
                    "routine_bind。用户关闭了例行会话时说明原因后直接结束。"
                )
            if prestart:
                names = "、".join(str(item["task_id"]) for item in prestart)
                reasons.append(
                    f"这是用户的 turn，结束后就不能再创建会话：{names} 还没有会话（attention 的 "
                    "needs_prestart）。按 tsw-orchestrate skill 为它们预启动：attempt_start"
                    f"（purpose: prestart，user_turn: true）→ {w('start_session')} → attempt_reco"
                    "ncile。"
                    "确实不该现在预启动时（例如用户要求先不开始），说明原因后直接结束。"
                )
            spare = pool[0] if pool else {}
            if spare.get("verify"):
                names = "、".join(str(item["spare_id"]) for item in spare["verify"])
                reasons.append(
                    f"有备用会话的进程不在运行（attention 的 spares.verify）：{names}。不要归档：先"
                    f"逐个 {w('get_session')}(session_id) 核对，再 spare_check"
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
                    f"{w('archive_session')}(session_id, reason=备用会话退役)，"
                    "再 spare_close（outcome：archived；会话已不存在或已归档为 missing；被拒为 "
                    "failed，result 为返回原文）。"
                )
            # Only once tsw is in use (a task has a session, or the pool had one): a fresh
            # install's first turns are not held up for spares nobody asked for yet.
            needs = int(spare.get("needs") or 0) if user_turn and in_use else 0
            if needs:
                reasons.append(
                    f"这是用户的 turn，结束后就不能再创建会话：备用会话池还差 {needs} 个"
                    "（attention "
                    "的 spares.needs）。按 tsw-orchestrate skill 补充："
                    "spare_start（user_turn: true）→ "
                    f"{w('start_session')} → spare_reconcile，逐个进行。用户关闭了备用会话池时说"
                    "明原因后"
                    "直接结束。"
                )
            if (prestart or needs or (state == "missing" and user_turn)) and known is None:
                reasons.append(workdeck_turn())
            return block("".join(reasons)) if reasons else None
        if who.role == "routine":
            # Nothing to check; the end of the turn is kept as live evidence (T250).
            routine_mod.record_turn_end(self.home, utc_now())
            return None
        if who.role != "worker":
            return None
        with self.ledger.view() as conn:
            row = row_dict(
                conn.execute(
                    "SELECT status, substate, cycle FROM tasks WHERE task_id = ?", (who.task_id,)
                ).fetchone()
            )
        if self.config.valid and who.phase == "live":
            try:
                self.ledger.commit(_turn_ended(who))
            except Exception as exc:  # observation only; never block on it
                print(f"tsw guard: turn_ended not recorded: {exc}", file=sys.stderr)
            self._record_via(who)
        if again or who.phase != "live" or not row or row["status"] != "in_progress":
            return None
        job = read_job(self.home, who)
        if row["substate"] == "reviewing" or (
            job
            and job["cycle"] == row["cycle"]
            and (
                job["status"] == "running"
                or (job["status"] == "starting" and time.time() < job["expires"])
            )
        ):
            return block(
                "评审进行中：先用 review_status 续查，仍在运行就等待；"
                "仅 review.failed 用 review_run 的 retry_of 重试，idle 时按账本续跑。"
            )
        return None

    def _turn_file(self, who: Identity) -> Path:
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(who.session_id or "none"))
        return self.home.cache_dir / TURNS_DIR / f"{name}.json"

    def _prompt_id(self) -> str | None:
        return self.hook.prompt_id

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
        read from the transcript at Stop, once the entry is written (CC018 §1). Messages
        injected later in the turn are attachments, not the turn's start, so they never change
        it. None when it cannot be read."""
        try:
            return self.host.turns().prompt_origin(
                self.hook.transcript,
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
        (``input.session_message_via``, DN018 §4).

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
            origins = self.host.turns().turn_origins(
                self.hook.transcript,
                turn_id,
                [str(n.get("prompt") or "") for n in seen],
            )
        except Exception:  # a note only; never block the end of the turn
            return
        notes: list[tuple[str, str, str | None]] = []
        for note, origin in zip(seen, origins, strict=True):
            message_id, channel = note.get("message_id"), self.host.turns().via(origin)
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
                    actor={"role": "user", "session_id": who.session_id, "via": self.hook.name},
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
        then its extra repositories (DN039 §1, T381) with their worktrees in the attempt's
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
