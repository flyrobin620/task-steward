"""The reviewers this version ships (DN013 §4): direct one-shot sessions that belong to no main
host, registered here where they are declared (DN049 §3.1). Their implementations stay in
``tsw/review/``; ``claude-headless`` is the Claude Code plugin's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tsw.plugins.api import PLUGIN_API, Registration
from tsw.plugins.catalog import SessionCaps

CODEX_APP_SERVER = SessionCaps(
    host="codex",
    execution="direct",
    interactive=False,  # B7: threads cannot be found again in time; reviewer only
    oneshot=True,
    read_only_enforced=True,
    incremental=True,
    user_direct_chat=True,
    wake="push",
    dispatch_window=False,
    prestart=False,
    reuse_session=True,
    open_existing_dir=True,
    oneshot_archive=True,  # thread/archive (CX042)
)
CODEX_EXEC = SessionCaps(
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
)
# ``copilot -p`` with only read-only tools available (CP004).
COPILOT_CLI = SessionCaps(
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
)


class Reviewer:
    """A reviewer's declaration: no links, no worktree."""

    def __init__(self, name: str, caps: SessionCaps) -> None:
        self.name = name
        self._caps = caps

    def capabilities(self) -> SessionCaps:
        return self._caps

    def session_href(self, session_ref: str) -> str | None:
        del session_ref
        return None

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        del worktree
        return [f"{self.name} 是一次性的评审会话，没有 worktree"]


def register() -> Registration:
    return Registration(
        name="tsw-reviewers",
        plugin_api=PLUGIN_API,
        sessions={
            "codex-app-server": Reviewer("codex-app-server", CODEX_APP_SERVER),
            "codex-exec": Reviewer("codex-exec", CODEX_EXEC),
            "copilot-cli": Reviewer("copilot-cli", COPILOT_CLI),
        },
    )
