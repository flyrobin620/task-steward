"""A Codex thread reaches the tsw MCP server (T369 prototype, CX001 §5).

The MCP server runs as its own process over stdio, registered as Codex registers it: no
``CLAUDE_CODE_HOST_SESSION_ID`` and ``TSW_HOST=codex``. Each ``tools/call`` names the thread in
``_meta.threadId`` the way codex-cli 0.163.0 sends it (measured, CX001 §2); the server takes the
caller from there. Without ``TSW_HOST`` the server ignores ``_meta`` as before.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import ORCH, Harness
from tests.support import REPO_ROOT, child_env
from tsw import lease
from tsw.home import Home
from tsw.storage.fs import FsStorage

pytestmark = pytest.mark.use_case("UC-CODEX-001")

LAUNCH = REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"
THREAD = "01a2253f-6587-7af0-a863-810f36e35b5a"
INIT = {
    "jsonrpc": "2.0",
    "id": 0,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18"},
}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def call(i: int, name: str, thread: str | None, **arguments: Any) -> dict[str, Any]:
    """A ``tools/call`` shaped like Codex's: the thread in ``_meta`` and in its turn metadata."""
    params: dict[str, Any] = {"name": name, "arguments": arguments}
    if thread:
        params["_meta"] = {
            "callId": f"exec-{i}",
            "x-codex-turn-metadata": {"session_id": thread, "thread_id": thread},
            "threadId": thread,
            "sessionId": thread,
        }
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": params}


def mcp(cwd: Path, *messages: Any, **env: str) -> list[dict[str, Any]]:
    child = child_env(**env)
    child.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
    child.update(env)
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(LAUNCH), "mcp"],
        input=lines,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child,
        cwd=cwd,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def by_id(replies: list[dict[str, Any]], i: int) -> dict[str, Any]:
    return next(r for r in replies if r.get("id") == i)


def payload(reply: dict[str, Any]) -> Any:
    return json.loads(reply["result"]["content"][0]["text"])


def listed(reply: dict[str, Any]) -> set[str]:
    return {t["name"] for t in reply["result"]["tools"]}


def attempt(home: Home, *, bind: str | None) -> Path:
    """T001's research attempt a1 with its execution directory; bound to ``bind`` if given."""
    h = Harness(home)
    h.register("T001", kind="research")
    h.plan("T001")
    workdir = home.root / "work" / "T001" / "a1"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    if bind:
        h.run(
            "attempt_reconcile",
            task_id="T001",
            attempt="a1",
            generation=started["events"][0]["data"]["generation"],
            outcome="created",
            session_ref=bind,
            brief_delivered=True,
        )
    # The harness schedules as machine "m1"; the MCP server below runs on this host.
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    return workdir


def progress_events(home: Home) -> list[Any]:
    return [e for e in FsStorage(home).read(since=0) if e.type == "worker.progress"]


def test_a_bound_codex_thread_is_the_worker_from_its_calls_meta(home: Home) -> None:
    workdir = attempt(home, bind=THREAD)
    replies = mcp(
        workdir,
        INIT,
        LIST,
        call(2, "whoami", THREAD),
        call(3, "progress_note", THREAD, task_id="T001", text="from codex"),
        call(4, "progress_note", None, task_id="T001", text="no thread named"),
        TSW_HOST="codex",
    )
    # The list follows the place (no call has named the thread yet): the worker's tools.
    assert {"whoami", "progress_note", "submit", "review_run"} <= listed(by_id(replies, 1))
    who = payload(by_id(replies, 2))
    assert (who["role"], who["task_id"], who["attempt"], who["session_id"]) == (
        "worker",
        "T001",
        "a1",
        THREAD,
    )
    assert who["cwd_consistent"] is True
    assert not by_id(replies, 3)["result"].get("isError")
    # A call without the thread is nobody's: refused, nothing recorded for it.
    assert by_id(replies, 4)["result"]["isError"] is True
    events = progress_events(home)
    assert [e.data["text"] for e in events] == ["from codex"]
    assert dict(events[0].actor) == {"role": "worker", "session_id": THREAD}


def test_an_unbound_thread_in_a_starting_attempt_waits_for_the_binding(home: Home) -> None:
    workdir = attempt(home, bind=None)
    replies = mcp(
        workdir,
        INIT,
        LIST,
        call(2, "whoami", THREAD),
        call(3, "progress_note", THREAD, task_id="T001", text="too early"),
        TSW_HOST="codex",
    )
    assert "progress_note" in listed(by_id(replies, 1))
    who = payload(by_id(replies, 2))
    assert (who["role"], who["pending"], who["pending_role"]) == ("none", True, "worker")
    refused = payload(by_id(replies, 3))
    assert refused["details"]["reason"] == "not_bound"
    assert progress_events(home) == []


def test_a_codex_thread_in_the_data_directory_is_the_orchestrator(home: Home) -> None:
    attempt(home, bind=None)
    replies = mcp(home.root, INIT, LIST, call(2, "whoami", "thread-orch"), TSW_HOST="codex")
    assert "task_dispatch" in listed(by_id(replies, 1))
    who = payload(by_id(replies, 2))
    assert (who["role"], who["session_id"]) == ("orchestrator", "thread-orch")


def test_without_tsw_host_the_calls_meta_is_ignored(home: Home) -> None:
    workdir = attempt(home, bind=THREAD)
    replies = mcp(workdir, INIT, LIST, call(2, "whoami", THREAD))
    assert listed(by_id(replies, 1)) == {"whoami"}
    who = payload(by_id(replies, 2))
    assert (who["role"], who["session_id"]) == ("none", None)


def test_the_calls_meta_wins_over_an_inherited_session_variable(home: Home) -> None:
    # Codex started from inside a Claude session passes the Claude session's id on to the tsw
    # server it starts: with TSW_HOST=codex the thread the call names is the caller (T371).
    workdir = attempt(home, bind=THREAD)
    replies = mcp(
        workdir,
        INIT,
        call(2, "whoami", THREAD),
        TSW_HOST="codex",
        CLAUDE_CODE_HOST_SESSION_ID="local_other",
    )
    who = payload(by_id(replies, 2))
    assert (who["role"], who["session_id"]) == ("worker", THREAD)


def test_without_tsw_host_the_session_variable_still_decides(home: Home) -> None:
    workdir = attempt(home, bind=THREAD)
    replies = mcp(
        workdir, INIT, call(2, "whoami", THREAD), CLAUDE_CODE_HOST_SESSION_ID="local_other"
    )
    who = payload(by_id(replies, 2))
    assert (who["role"], who["session_id"]) == ("none", "local_other")


def test_the_ledger_is_untouched_by_listing(home: Home) -> None:
    workdir = attempt(home, bind=THREAD)
    before = len(list(FsStorage(home).read(since=0)))
    mcp(workdir, INIT, LIST, TSW_HOST="codex")
    assert len(list(FsStorage(home).read(since=0))) == before


def test_an_inherited_session_variable_neither_lists_nor_calls(home: Home) -> None:
    """T371 review r1 F5: with TSW_HOST=codex the list follows the place and a call without a
    thread is nobody's, even when the server inherited a Claude session id."""
    workdir = attempt(home, bind=THREAD)
    replies = mcp(
        workdir,
        INIT,
        LIST,
        call(2, "whoami", None),
        TSW_HOST="codex",
        CLAUDE_CODE_HOST_SESSION_ID="local_other",
    )
    assert {"whoami", "progress_note", "submit"} <= listed(by_id(replies, 1))
    who = payload(by_id(replies, 2))
    assert (who["role"], who["session_id"]) == ("none", None)
