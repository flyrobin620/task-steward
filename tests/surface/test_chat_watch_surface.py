"""A worker's chat watch through the real surfaces (DN006 §8.9.5a, T395): the worker's MCP server
over stdio adds it, the routine session's MCP server lists and runs it, its PostToolUse hook
process keeps the page fetched, and the notice is addressed to the worker."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.support import child_env, run_json, slack
from tests.surface.test_follow_up_surface import mcp, result
from tests.surface.test_requirement_change_surface import (
    INIT,
    LIST,
    MACHINE,
    ORCH,
    PLUGIN,
    call,
    ok,
)

CHAT = "19:meeting_x_thread_v2"


def teams_id(at: str) -> str:
    return str(int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000))


@pytest.fixture
def started(tmp_path: Path) -> tuple[Path, Path]:
    """T001 in progress with worker session w-1 in its own directory."""
    code, out = run_json("init")
    assert code == 0
    home = Path(out["home"])
    (home / "config" / "task-steward.json").write_text(
        json.dumps({"version": 1, "repositories": {"demo": {"path": "~/src/demo"}}}),
        encoding="utf-8",
    )
    assert run_json("lease", "acquire", "--session", "orch-1", "--machine", MACHINE)[0] == 0
    workdir = tmp_path / "wt"
    workdir.mkdir()
    task = {"title": "t", "repo": "demo", "kind": "code", "goal": "g", "acceptance": ["a"]}
    ok("task_register", ORCH, task_id="T001", **task)
    ok("task_plan", ORCH, task_id="T001", reason="无依赖")
    ok("task_dispatch", ORCH, task_id="T001", workdir=str(workdir), user_turn=True)
    begun = ok("attempt_start", ORCH, task_id="T001", purpose="dispatch", user_turn=True)
    ok(
        "attempt_reconcile",
        ORCH,
        task_id="T001",
        attempt="a1",
        generation=begun["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    return home, workdir


def fetched_hook(home: Path, cwd: Path, arguments: Any, page: Any) -> str:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(PLUGIN), "guard", "PostToolUse"],
        input=json.dumps(
            {
                "cwd": str(cwd),
                "hook_event_name": "PostToolUse",
                "tool_name": "mcp__workiq__fetch",
                "tool_input": arguments,
                "tool_response": [{"type": "text", "text": json.dumps(page)}],
            }
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child_env(CLAUDE_CODE_HOST_SESSION_ID="r-1"),
        timeout=slack(60),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_watch_added_over_mcp_tells_its_worker(started: tuple[Path, Path]) -> None:
    home, workdir = started
    begun = ok("routine_start", ORCH, user_turn=True)
    ok("routine_bind", ORCH, generation=begun["events"][0]["data"]["generation"], session_id="r-1")
    replies = mcp(
        workdir,
        "w-1",
        INIT,
        LIST,
        call(2, "chat_watch_add", chat_id=CHAT, user_id="me", label="等回复"),
        call(3, "chat_watch_add", task_id="T002", chat_id=CHAT, user_id="me"),
    )
    tools = {t["name"]: t for t in replies[1]["result"]["tools"]}
    assert {"chat_watch_add", "chat_watch_remove"} <= set(tools)
    assert tools["chat_watch_add"]["inputSchema"]["required"] == ["task_id", "chat_id"]
    added = result(replies[2])["events"][0]
    assert added["type"] == "routine.watch_added" and added["data"]["watch_id"] == "W-T001-1"
    # A worker only ever touches its own task.
    assert "task_scope" in replies[3]["result"]["content"][0]["text"]

    cwd = home / "routine"
    run = mcp(cwd, "r-1", INIT, LIST, call(2, "routine_board"))
    assert "chat_watch_add" not in {t["name"] for t in run[1]["result"]["tools"]}
    (row,) = [j for j in result(run[2])["jobs"] if j["job_id"] == "chat-watch"]
    assert row["run"] == {"job_id": "chat-watch", "watch_id": "W-T001-1"}
    at = "2030-01-01T00:00:00.000Z"
    page = {
        "results": [
            {
                "data": {
                    "@odata.count": 1,
                    "value": [
                        {
                            "id": teams_id(at),
                            "createdDateTime": at,
                            "messageType": "message",
                            "from": {"user": {"id": "colleague"}},
                        }
                    ],
                },
                "statusCode": 200,
            }
        ]
    }
    told = fetched_hook(home, cwd, row["fetch"]["arguments"], page)
    assert "routine_run" in told
    ran = mcp(cwd, "r-1", INIT, call(1, "routine_run", **row["run"]))
    out = result(ran[1])
    assert out["events"][0]["type"] == "routine.watch_notified"
    forward = out["forward"]
    assert forward["send"] is True and forward["session_id"] == "w-1"
    assert forward["message"].startswith("[TaskSteward chat-watch] T001 的监视项 W-T001-1")
    assert forward["fallback"]["session_id"] == "orch-1"
    removed = mcp(workdir, "w-1", INIT, call(1, "chat_watch_remove", watch_id="W-T001-1"))
    assert result(removed[1])["events"][0]["type"] == "routine.watch_removed"
