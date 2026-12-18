"""The spare-session pool (DN038, T363) through the real MCP server, hook processes and the
Dashboard's HTTP interface, each a separate process. The sessions' registry and inboxes are fakes in
the test's own ``CLAUDE_CONFIG_DIR`` (tests/fixtures/fake_inbox.py)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.fake_inbox import TOKEN, FakeInbox
from tests.machine_harness import Harness
from tests.surface.hosts.claude_code.test_host_surface import INIT, LIST, NOTE, call, mcp, payload
from tests.surface.test_direct_surface import (  # pyright: ignore[reportPrivateUsage]
    App,
    _serve,
    handed_back,
)
from tests.surface.test_routine_surface import by_id, hook
from tsw.home import Home

# The Dashboard and the hooks read the real clock, the harness's is in the past.
YOUNG = {"scheduling": {"spare": {"enabled": True, "count": 2, "max_age_hours": 1_000_000}}}


@pytest.mark.use_case("UC-SPARE-001")
@pytest.mark.use_case("UC-SPARE-003")
def test_a_spare_session_over_stdio_and_hooks(home: Home) -> None:
    handed_back(Harness(home, YOUNG))  # the configuration; this machine's orch-1 takes the lease
    root = home.root
    started = by_id(
        mcp(
            root,
            root,
            "orch-1",
            INIT,
            NOTE,
            call(1, "lease_acquire"),
            call(2, "spare_start", user_turn=True),
        )
    )
    out = payload(started[2])
    cwd = Path(out["cwd"])
    assert cwd.is_dir() and cwd.name == "S1" and out["title"] == "[备用] S1"
    # Before the reconcile the new session sees only whoami, and calls wait.
    pending = by_id(
        mcp(root, cwd, "s-1", INIT, NOTE, LIST, call(2, "spare_moved", outcome="moved"))
    )
    assert {t["name"] for t in pending[1]["result"]["tools"]} == {"whoami"}
    reconciled = by_id(
        mcp(
            root,
            root,
            "orch-1",
            INIT,
            NOTE,
            call(1, "spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1"),
            call(2, "attention"),
        )
    )
    assert "error" not in reconciled[1]
    # Its process is not in the registry: kept and listed to check, not retired (T380).
    spares = payload(reconciled[2])["spares"][0]
    assert [(a["spare_id"], a["host"]) for a in spares["available"]] == [("S1", "unverified")]
    assert [v["spare_id"] for v in spares["verify"]] == ["S1"] and spares["retire"] == []
    checked = by_id(
        mcp(
            root,
            root,
            "orch-1",
            INIT,
            NOTE,
            call(1, "spare_check", spare_id="S1", outcome="present", result="isArchived: false"),
            call(2, "attention"),
        )
    )
    assert "error" not in checked[1]
    assert payload(checked[2])["spares"][0]["verify"] == []
    me = by_id(mcp(root, cwd, "s-1", INIT, NOTE, call(1, "whoami")))
    assert payload(me[1])["role"] == "spare" and payload(me[1])["spare_id"] == "S1"
    # The hooks: told to wait, no session or timer before a claim (CC-B10); the user's words
    # claim it. Its files are the host's to judge (decision 0008).
    start = hook(root, "s-1", "SessionStart", cwd, hook_event_name="SessionStart")
    assert "备用会话 S1" in start["hookSpecificOutput"]["additionalContext"]
    denied = hook(
        root,
        "s-1",
        "PreToolUse",
        cwd,
        tool_name="mcp__ccd_session__start_session",
        tool_input={"name": "x"},
    )
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "CC-B10" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    claimed = hook(root, "s-1", "UserPromptSubmit", cwd, prompt="你好，帮我看个问题")
    assert "set_session_title" in claimed["hookSpecificOutput"]["additionalContext"]
    after = by_id(mcp(root, cwd, "s-1", INIT, NOTE, call(1, "whoami")))
    assert payload(after[1])["claimed_as"] == "chat" and payload(after[1])["role"] == "none"


@pytest.fixture
def app(home: Home) -> Iterator[App]:
    Harness(home, YOUNG)
    yield from _serve("status", "serve")


def signed_in(app: App) -> None:
    status, headers, _ = app.request("GET", f"/?token={app.token}")
    assert status == 303
    app.cookie = headers["Set-Cookie"].split(";")[0]


def post(app: App, body: dict[str, Any], token: bool = True) -> tuple[int, Any]:
    headers = {"Origin": f"http://127.0.0.1:{app.port}"}
    if token:
        headers["X-TSW-Token"] = app.token
    status, _, raw = app.request("POST", "/api/tasks/new", body, headers)
    return status, json.loads(raw)


@pytest.mark.use_case("UC-SPARE-004")
def test_dashboard_new_task_over_http(home: Home, app: App) -> None:
    h = Harness(home, YOUNG)
    signed_in(app)
    h.run("spare_start", user_turn=True)
    h.run("spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1")
    # orch-1 keeps the lease: the Dashboard records nothing, it only writes to that inbox.
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    body = {"text": "给 workdeck 门户加一个深色主题", "command_id": "new-task-s1"}
    # The orchestrator is not running: nothing is written.
    status, result = post(app, body)
    assert (status, result["code"]) == (409, "not_running")
    spare_inbox = FakeInbox(sessions, "s-1", pid=4243)
    main = FakeInbox(sessions, "orch-1")
    try:
        status, _, page = app.request("GET", "/")
        html = page.decode("utf-8")
        assert status == 200 and 'id="new-task"' in html and 'id="new-session"' not in html
        status, _, raw = app.request("GET", "/api/spares")
        pool = json.loads(raw)
        assert status == 200 and [a["spare_id"] for a in pool["available"]] == ["S1"]
        # The same admission as the other buttons: the page's token in the header.
        assert post(app, body, token=False)[0] == 403
        status, result = post(app, body)
        assert status == 200, result
        assert (result["state"], result["session_id"]) == ("sent", "orch-1")
        assert [a["spare_id"] for a in result["pool"]["available"]] == ["S1"]
        assert TOKEN not in json.dumps(result)
        [sent] = main.wait(1)
        assert sent["from"] == "tsw-dashboard"
        assert sent["message"]["content"] == (
            "[TaskSteward Dashboard 新建任务 new-task-s1]\n" + body["text"]
        )
        status, result = post(app, body)
        assert (status, result["duplicate"]) == (200, True)
        assert len(main.wait(2, timeout=1)) == 1 and not spare_inbox.received
    finally:
        main.close()
        spare_inbox.close()
    # No spare was claimed: the orchestrator dispatches the task it takes in.
    assert h.query("SELECT status FROM spares") == [{"status": "available"}]


@pytest.mark.use_case("UC-SPARE-002")
def test_a_task_claims_a_spare_over_stdio(home: Home) -> None:
    h = Harness(home, YOUNG)  # the harness's repository has no checkout: a plain folder
    h.register("T001")
    h.plan("T001")
    h.run("spare_start", user_turn=True)
    h.run("spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1")
    handed_back(h)
    root = home.root
    # The spare session runs: the host's registry names it with an inbox.
    running = FakeInbox(Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions", "s-1")
    try:
        orch = _dispatch(root)
    finally:
        running.close()
    started = payload(orch[3])
    assert started["session_id"] == "s-1" and "[TaskSteward 派发]" in started["claim_message"]
    _bind_and_move(root, started)


def _dispatch(root: Path) -> dict[Any, dict[str, Any]]:
    return by_id(
        mcp(
            root,
            root,
            "orch-1",
            INIT,
            NOTE,
            call(1, "lease_acquire"),
            call(2, "task_dispatch", task_id="T001", user_turn=False, spare=True),
            call(
                3,
                "attempt_start",
                task_id="T001",
                purpose="dispatch",
                user_turn=False,
                spare="S1",
            ),
        )
    )


def _bind_and_move(root: Path, started: dict[str, Any]) -> None:
    target = Path(started["target"])
    bound = by_id(
        mcp(
            root,
            root,
            "orch-1",
            INIT,
            NOTE,
            call(
                1,
                "attempt_reconcile",
                task_id="T001",
                attempt="a1",
                generation=started["generation"],
                outcome="created",
                session_ref="s-1",
                brief_delivered=True,
            ),
        )
    )
    assert "error" not in bound[1]
    # The session makes its folder (the claim message's step 1) and records the move.
    target.mkdir(parents=True)
    spare_dir = root / "spares" / "S1"
    moved = by_id(
        mcp(
            root,
            spare_dir,
            "s-1",
            INIT,
            NOTE,
            call(1, "whoami"),
            call(2, "spare_moved", outcome="moved"),
        )
    )
    assert payload(moved[1])["role"] == "worker" and payload(moved[1])["cwd_consistent"] is True
    out = payload(moved[2])
    assert out["events"][0]["type"] == "spare.moved"
    assert out["wake"]["session_id"] == "orch-1" and "[TaskSteward 开始]" in out["wake"]["message"]
