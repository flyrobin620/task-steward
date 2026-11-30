"""Capability declarations of the plugin implementations this version ships (DN006 §7.3, §8.6).

Configuration validation (DN003 §4 rule 4 and 8) decides from these declarations, never from a
host name. Implementations not listed here are not available in this version.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SessionCaps:
    host: str
    execution: Literal["direct", "delegated"]
    interactive: bool
    oneshot: bool
    read_only_enforced: bool
    incremental: bool
    user_direct_chat: bool
    wake: Literal["push", "poll", "none"]
    dispatch_window: bool
    prestart: bool
    reuse_session: bool
    open_existing_dir: bool
    timer: bool = False  # the host wakes the session on a schedule (DN006 §8.9)
    timer_days: int | None = None  # how long the host keeps a recurring timer, if limited
    # The host tells the session that started another one whenever that one ends a turn, and
    # can undo the link: the orchestrator detaches the routine session (DN006 §8.9.7).
    detach: bool = False
    # tsw can archive the one-shot threads it started, when the worker submits (DN004 §3.5).
    oneshot_archive: bool = False


@dataclass(frozen=True)
class ChannelCaps:
    request_response: bool
    notify: bool
    collect: Literal["push", "poll", "none"]
    execution: Literal["direct", "delegated"]


SESSIONS: dict[str, SessionCaps] = {
    "claude-app": SessionCaps(
        host="claude-code",
        execution="delegated",
        interactive=True,
        oneshot=False,
        read_only_enforced=False,
        incremental=False,
        user_direct_chat=True,
        wake="push",
        dispatch_window=True,
        prestart=True,
        reuse_session=True,
        open_existing_dir=True,
        timer=True,  # CronCreate in the session (CC006 §6)
        timer_days=7,  # recurring CronCreate tasks expire after seven days
        detach=True,  # side-sessions-event on every turn; detach_session (CC006 §6.1)
    ),
    # ``claude -p`` started by tsw with only read-only tools (CC004).
    "claude-headless": SessionCaps(
        host="claude-code",
        execution="direct",
        interactive=False,  # not verified for workers yet (DN006 §7.3)
        oneshot=True,
        read_only_enforced=True,  # --tools Read,Grep,Glob, dontAsk
        incremental=True,
        user_direct_chat=False,
        wake="none",
        dispatch_window=False,
        prestart=False,
        reuse_session=True,
        open_existing_dir=True,
    ),
    # Reviewer (one read-only thread per round, CX004) and, with the ``codex`` host integration,
    # orchestrator and worker (CX006 §5): tsw starts the worker's thread itself
    # (``session_launch``), writes the thread to a recovery file before its first turn runs and
    # finds an unrecorded thread again by its directory and the first line of its first message
    # (the correlation tag ``tsw-session: <session name>``, CX006 §5.3).
    "codex-app-server": SessionCaps(
        host="codex",
        execution="direct",
        interactive=True,
        oneshot=True,
        read_only_enforced=True,
        incremental=True,
        user_direct_chat=True,  # the Codex desktop app, or ``codex resume``
        wake="push",  # session_send (CX006 §5.4)
        dispatch_window=False,
        prestart=True,  # a standby thread runs one turn first; session_send delivers the brief
        reuse_session=True,
        open_existing_dir=True,
        oneshot_archive=True,  # thread/archive (CX004 §6)
    ),
    "codex-exec": SessionCaps(
        host="codex",
        execution="direct",
        interactive=False,
        oneshot=True,
        read_only_enforced=True,
        incremental=False,
        user_direct_chat=False,
        wake="none",
        dispatch_window=False,
        prestart=False,
        reuse_session=False,
        open_existing_dir=True,
    ),
    # ``copilot -p`` with only read-only tools available (CP004).
    "copilot-cli": SessionCaps(
        host="copilot",
        execution="direct",
        interactive=False,
        oneshot=True,
        read_only_enforced=True,
        incremental=True,  # --resume
        user_direct_chat=False,
        wake="none",
        dispatch_window=False,
        prestart=False,
        reuse_session=True,
        open_existing_dir=True,
    ),
}

CHANNELS: dict[str, ChannelCaps] = {
    "in-session": ChannelCaps(
        request_response=True, notify=False, collect="push", execution="direct"
    ),
    # Cards go out from the orchestrator; replies come back through the routine board
    # (DN006 §8.7). No notify in this version.
    "teams-chat": ChannelCaps(
        request_response=True, notify=False, collect="poll", execution="delegated"
    ),
}

HOST_INTEGRATIONS = ("claude-code", "codex")
# How firmly each host integration enforces tsw's rules (DN006 §6.3): ``codex`` is enforced once
# the user trusted the plugin's hooks (CX006 §4.3); a session whose hooks never ran
# (``whoami.hooks`` is ``unseen``) is treated as advisory whatever the host declares.
HOST_ENFORCEMENT: dict[str, Literal["enforced", "advisory"]] = {
    "claude-code": "enforced",
    "codex": "enforced",
}
# Neutral permission modes (DN003 §3.1) as each host names them (CC006 §3, CX006 §6). For
# ``codex`` the name is the thread's sandbox; ``CODEX_APPROVALS`` gives its approval policy.
PERMISSION_NAMES: dict[str, dict[str, str]] = {
    "claude-code": {
        "ask": "default",
        "edits": "acceptEdits",
        "auto": "auto",
        "full": "bypassPermissions",
    },
    "codex": {
        "ask": "read-only",
        "edits": "workspace-write",
        # The user's decision (F-T369-3): the Windows workspace-write sandbox cannot run shell
        # commands, so a worker runs unsandboxed and tsw's hooks keep it in bounds (CX006 §4.4).
        "auto": "danger-full-access",
        "full": "danger-full-access",
    },
}
CODEX_APPROVALS: dict[str, str] = {
    "ask": "on-request",
    "edits": "never",
    "auto": "never",
    "full": "never",
}
STORAGE_BACKENDS = ("fs",)
