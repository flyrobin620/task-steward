"""The routine session on the Copilot app (CP019): with no tool to clear a session, a context due
for clearing replaces the routine session by its next generation (DN019 §7, DN049 §8, T423).

Through the real tools and the MCP server with the Copilot host's identity; the app itself is
outside the test (its tool calls are what the session would do).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.home import Home
from tsw.host.mcp import Server
from tsw.machine import routine as routine_mod
from tsw.machine.base import Caller
from tsw.plugins import registry

pytestmark = pytest.mark.use_case("UC-ROUTINE-001")
ROUTINE = "routine-copilot-1"


@pytest.fixture(autouse=True)
def copilot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("COPILOT_AGENT_SESSION_ID", "COPILOT_SESSION_CWD", "TSW_HOST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def harness(home: Home) -> Harness:
    settings = dict(registry.host("copilot").default_config())
    settings["roles"] = {**settings["roles"], "reviewer": {"session": "codex-app-server"}}
    return Harness(home, settings)


def server_for(home: Home, session: str) -> Server:
    server = Server(home, {"TSW_HOST": "copilot", "COPILOT_AGENT_SESSION_ID": session}, home.root)
    server.machine = MACHINE
    return server


def call(server: Server, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """A tools/call as the app makes it: through the server's JSON-RPC, in the host's words."""
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
    )
    result = reply[0]["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def routine_state(h: Harness) -> dict[str, object]:
    with h.ledger.view() as conn:
        cache = routine_mod.load_cache(h.home)
        return routine_mod.status(conn, h.config, h.clock.now, cache)


def test_a_context_due_for_clearing_replaces_the_routine_session(home: Home) -> None:
    h = harness(home)
    started = h.run("routine_start", user_turn=False)["events"][0]["data"]
    assert started["detach"] is False
    h.run("routine_bind", generation=1, session_id=ROUTINE)
    routine = Caller(role="routine", session_id=ROUTINE, machine=MACHINE)
    server = server_for(home, ROUTINE)
    first = call(server, "routine_board", {})
    assert [m["action"] for m in first["maintenance"]] == ["arm"]
    h.run("routine_armed", routine, job_ref="auto-1", cron="*/10 * * * *", interval_minutes=10)

    # A day later: no clear_context here; the board asks this generation to delete its timer.
    h.clock.now = "2026-11-06T00:00:01Z"
    due = call(server, "routine_board", {})
    assert due["jobs"] == []
    (disarm,) = due["maintenance"]
    assert (disarm["action"], disarm["job_ref"], disarm["rotate"]) == ("disarm", "auto-1", True)
    assert "save_session_automation" in disarm["do"]
    # The routine cache may be lost meanwhile: the replacement does not depend on it.
    (home.cache_dir / "routine.json").unlink()
    done = call(server, "routine_disarmed", {"job_ref": "auto-1", "result": "Automation cleared."})
    event = done["events"][0]
    assert event["type"] == "routine.disarmed" and event["data"]["rotate"] is True
    # The host's answer is not CronDelete's: unconfirmed, and replaced all the same.
    assert event["data"]["deleted"] is False
    forward = done["forward"]
    assert forward["send"] is True and forward["session_id"] == "orch-1"
    assert "请换代" in forward["message"] and "archive_session" in forward["message"]

    state = routine_state(h)
    assert (state["state"], state["generation"], state["session_id"]) == ("rotating", 1, ROUTINE)
    # Still woken (the deletion did not take): it runs its jobs, is not armed again, and does
    # not ask to be replaced twice.
    h.clock.now = "2026-11-06T00:10:00Z"
    later = call(server, "routine_board", {})
    assert later["maintenance"] == []
    assert [j["job_id"] for j in later["jobs"]] == ["handoff-scan", "session-scan"]

    # The orchestrator archives this generation and starts the next one, in any turn.
    h.run("routine_archived", generation=1, result="Archived session.")
    assert routine_state(h)["state"] == "missing"
    nxt = h.run("routine_start", user_turn=False)["events"][0]["data"]
    assert nxt["session_name"] == "routine-g2"
    h.run("routine_bind", generation=2, session_id="routine-copilot-2")
    fresh = call(server_for(home, "routine-copilot-2"), "routine_board", {})
    assert [m["action"] for m in fresh["maintenance"]] == ["arm"]


def test_the_routine_session_is_told_it_is_replaced_not_cleared(home: Home) -> None:
    from tsw.guard.rules import Rules  # noqa: PLC0415
    from tsw.hosts.copilot.hooks import CODEC  # noqa: PLC0415

    h = harness(home)
    h.run("routine_start", user_turn=False)
    h.run("routine_bind", generation=1, session_id=ROUTINE)
    start = CODEC.decode(
        "sessionStart", {"sessionId": ROUTINE, "cwd": str(home.root), "source": "new"}
    )
    decision = Rules(home, {}, registry.host("copilot")).run(start)
    assert decision is not None
    assert "上下文到期要换代" in decision.text and "clear_session" not in decision.text
