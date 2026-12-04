"""The Dashboard's delivery into running sessions, through the host (DN049 §3.9).

Answering a question (DN025) and asking for a new task (DN026) from the Dashboard put the user's
words into a running session, and the spare pool asks whether a session still runs (DN038). How
is the host integration's (``HostIntegration.session_inbox``, Claude Code: the session's inbox,
CC018 §1). A host without it (``HostCaps.dashboard_delivery`` false) gets :class:`NoDelivery`:
nothing is delivered and the reason is said, so the user answers in the session itself (DN025
item 4), and no session counts as running.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tsw.plugins import words
from tsw.plugins.api import SessionInbox

SENDER = "tsw-dashboard"  # who the Dashboard's messages are from (DN025 item 4)
MAX_CHARS = 4000  # what the Dashboard accepts as one message (DN025 item 4)
UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class Outcome:
    state: str
    detail: str = ""


class NoDelivery:
    """The delivery of a host that cannot put messages into running sessions."""

    SENDER = SENDER
    MAX_CHARS = MAX_CHARS

    def sessions_dir(self) -> Path:
        return Path()

    def targets(self, host_session_id: str, directory: Path | None = None) -> list[Any]:
        del host_session_id, directory
        return []

    def deliver(self, host_session_id: str, text: str, directory: Path | None = None) -> Outcome:
        del host_session_id, text, directory
        return Outcome(
            UNSUPPORTED,
            f"{words.w('app')} 不能把消息投递到运行中的会话：请在会话中直接输入",
        )


def session_inbox() -> SessionInbox:
    """The delivery of the current host (the process's: the Dashboard serves one data
    directory)."""
    found = words.current().session_inbox()
    return found if found is not None else cast("SessionInbox", NoDelivery())
