"""Binding marks (DN049 §3.3): a session a host may start before the main session registers it
names the mark its prompt carried, and tsw records which session that is.

``whoami(binding)`` names it on the MCP side; a host whose session-start hook sees the first
prompt (Copilot's ``initialPrompt``) names it there, before the session's first tool call.
Either way the session is the pending session of that attempt or routine generation until the
main session registers it; a mark that names no session being started, or one another session
named, is refused.
"""

from __future__ import annotations

import re
from typing import Any

from tsw.commands import Command, CommitContext
from tsw.errors import rejected
from tsw.events import EventDraft
from tsw.host.identity import binding_live, binding_of
from tsw.ledger import Ledger

# What attempt_start and routine_start write (tsw.machine.orchestrator._binding, routine_start).
MARK = re.compile(r"\btsw-[a-z0-9][a-z0-9-]*-g\d+-[0-9a-f]{8}\b")


def find(text: str | None) -> str | None:
    """The binding mark a prompt carries, if any."""
    found = MARK.search(text or "")
    return found.group(0) if found else None


def name(ledger: Ledger, session: str, binding: str, via: str) -> None:
    """Record that ``session`` named ``binding`` (``attempt.session_seen``); idempotent."""

    def build(ctx: CommitContext) -> list[EventDraft]:
        found = binding_of(ctx.conn, binding)
        if found is None:
            raise rejected("没有这个绑定标记", reason="unknown_binding", binding=binding)
        if found["session_id"] == session:
            return []  # named before (a retried call, or both the hook and whoami)
        if not binding_live(ctx.conn, found):
            raise rejected(
                "这个绑定标记的 attempt 或例行代次已不再等待会话（已失效或已登记了别的会话）",
                reason="binding_stale",
                binding=binding,
            )
        if found["session_id"]:
            raise rejected(
                "这个绑定标记已由另一个会话关联", reason="binding_taken", binding=binding
            )
        data: dict[str, Any] = {
            "binding": binding,
            "session_id": session,
            "kind": found["kind"],
            "generation": found["generation"],
        }
        if found["kind"] == "routine":
            return [EventDraft(type="attempt.session_seen", data=data)]
        return [
            EventDraft(
                type="attempt.session_seen",
                task_id=str(found["task_id"]),
                attempt=str(found["attempt"]),
                data={**data, "attempt": found["attempt"]},
            )
        ]

    ledger.commit(
        Command(
            actor={"role": "none", "session_id": session, "via": via},
            input={"op": "whoami_binding", "binding": binding},
            build=build,
        )
    )
