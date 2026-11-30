"""A Codex data directory through its real surfaces (CX006 §4, §5): the stdio MCP server
registered as the Codex plugin registers it (``TSW_HOST=codex``, the caller in each call's
``_meta``) calling ``session_launch``, ``session_send`` and ``session_apply``, and ``tsw guard
<Event> --host codex`` reading Codex-shaped hook payloads (``session_id``, ``tool_name`` ``Bash``
and ``apply_patch`` with ``tool_input.command``, ``stop_hook_active``; measured M2).

The ``codex`` command is the stand-in ``tests/fixtures/fake_codex.py``; no model is called.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import FakeCodex, codex_harness, wait_done
from tests.machine_harness import ORCH
from tests.support import REPO_ROOT, child_env
from tsw import lease
from tsw.home import Home
from tsw.storage.fs import FsStorage

pytestmark = pytest.mark.use_case("UC-CODEX-004")

LAUNCH = REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"
ORCH_THREAD = "019a-orchestrator-thread"
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def call(i: int, name: str, thread: str, **arguments: Any) -> dict[str, Any]:
    meta = {"threadId": thread, "x-codex-turn-metadata": {"thread_id": thread}}
    params = {"name": name, "arguments": arguments, "_meta": meta}
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": params}


def environment(fake: FakeCodex, **extra: str) -> dict[str, str]:
    env = child_env(TSW_HOST="codex", **fake.env(), **extra)
    env.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
    env.update(extra)
    env["PATH"] = fake.path(env["PATH"])
    return env


def mcp(cwd: Path, env: dict[str, str], *messages: Any) -> dict[int, Any]:
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(LAUNCH), "mcp"],
        input=lines,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return {r["id"]: r for r in replies if "id" in r}


def payload(reply: dict[str, Any]) -> Any:
    return json.loads(reply["result"]["content"][0]["text"])


def guard(event: str, cwd: Path, env: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(LAUNCH), "guard", event, "--host", "codex"],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


@pytest.fixture
def fake(tmp_path: Path) -> FakeCodex:
    return FakeCodex(tmp_path / "fake-codex")


def dispatched(home: Home) -> dict[str, Any]:
    """T001 dispatched and its session about to be created, the lease free for this machine."""
    h = codex_harness(home)
    h.register("T001", kind="research")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    return out["events"][0]["data"]


def test_the_main_session_launches_a_worker_thread_through_mcp(home: Home, fake: FakeCodex) -> None:
    started = dispatched(home)
    env = environment(fake)
    replies = mcp(
        home.root,
        env,
        INIT,
        LIST,
        call(2, "lease_acquire", ORCH_THREAD),
        call(
            3,
            "session_launch",
            ORCH_THREAD,
            task_id="T001",
            attempt=started["attempt"],
            generation=started["generation"],
        ),
        call(4, "whoami", ORCH_THREAD),
    )
    tools = {t["name"] for t in replies[1]["result"]["tools"]}
    assert {"session_launch", "session_send", "session_apply"} <= tools
    out = payload(replies[3])
    assert out["outcome"] == "launched" and out["recorded"] == "attempt.bound"
    assert "codex resume" in out["open"]
    who = payload(replies[4])
    assert (who["host"], who["hooks"]) == ("codex", "unseen")
    bound = [e for e in FsStorage(home).read(since=0) if e.type == "attempt.bound"]
    assert bound[-1].data["session_ref"] == out["thread_id"]
    assert dict(bound[-1].actor) == {"role": "orchestrator", "session_id": ORCH_THREAD}
    wait_done(home)
    workdir = home.root / "work" / "T001" / "a1"
    # The worker wakes the main session; the main session's hook knows tsw's message.
    worker = mcp(
        workdir,
        env,
        INIT,
        call(2, "session_send", out["thread_id"], to=ORCH_THREAD, message="T001 回传"),
        call(3, "session_send", out["thread_id"], to="someone", message="x"),
    )
    sent = payload(worker[2])
    assert sent["delivered"] == "accepted"
    assert payload(worker[3])["details"]["reason"] == "recipient_denied"
    wait_done(home, count=2)
    text = fake.execs()[-1]["stdin"]
    prompt = {"session_id": ORCH_THREAD, "cwd": str(home.root), "prompt": text}
    assert guard("UserPromptSubmit", home.root, env, prompt) == {}
    # session_apply: the thread's title follows the task (here already the one tsw gave).
    applied = mcp(
        home.root,
        env,
        INIT,
        call(2, "session_apply", ORCH_THREAD, task_id="T001", attempt="a1", action="title"),
    )
    assert payload(applied[2])["action"] == "none"


def test_a_claude_data_directory_does_not_list_the_codex_tools(home: Home, fake: FakeCodex) -> None:
    replies = mcp(home.root, environment(fake), INIT, LIST)
    tools = {t["name"] for t in replies[1]["result"]["tools"]}
    assert not {"session_launch", "session_send", "session_apply"} & tools


def bound_worker(home: Home, fake: FakeCodex) -> tuple[str, Path, dict[str, str]]:
    started = dispatched(home)
    env = environment(fake)
    replies = mcp(
        home.root,
        env,
        INIT,
        call(2, "lease_acquire", ORCH_THREAD),
        call(
            3,
            "session_launch",
            ORCH_THREAD,
            task_id="T001",
            attempt=started["attempt"],
            generation=started["generation"],
        ),
    )
    wait_done(home)
    return payload(replies[3])["thread_id"], home.root / "work" / "T001" / "a1", env


@pytest.mark.use_case("UC-CODEX-003")
def test_codex_hooks_guard_the_worker_from_the_payload_session(home: Home, fake: FakeCodex) -> None:
    thread, workdir, env = bound_worker(home, fake)
    # Started from a Claude session, Codex passes its variable on: --host codex ignores it.
    env["CLAUDE_CODE_HOST_SESSION_ID"] = "local_claude_session"
    base = {"session_id": thread, "cwd": str(workdir), "turn_id": "t1", "model": "gpt-6-astra"}
    start = guard("SessionStart", workdir, env, {**base, "hook_event_name": "SessionStart"})
    assert "T001" in start["hookSpecificOutput"]["additionalContext"]
    ledger_patch = (
        "*** Begin Patch\n*** Update File: ../../../ledger/x.jsonl\n@@\n-a\n+b\n*** End Patch\n"
    )
    denied = guard(
        "PreToolUse",
        workdir,
        env,
        {**base, "tool_name": "apply_patch", "tool_input": {"command": ledger_patch}},
    )
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "ledger/" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    outside = "*** Begin Patch\n*** Add File: ../../../../elsewhere.txt\n+x\n*** End Patch\n"
    denied = guard(
        "PreToolUse",
        workdir,
        env,
        {**base, "tool_name": "apply_patch", "tool_input": {"command": outside}},
    )
    assert "只能写入本任务的可写路径" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    inside = "*** Begin Patch\n*** Add File: notes.md\n+x\n*** End Patch\n"
    allowed = guard(
        "PreToolUse",
        workdir,
        env,
        {**base, "tool_name": "apply_patch", "tool_input": {"command": inside}},
    )
    assert allowed == {}
    push = guard(
        "PreToolUse",
        workdir,
        env,
        {**base, "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}},
    )
    assert push["hookSpecificOutput"]["permissionDecision"] == "deny"
    stop = guard("Stop", workdir, env, {**base, "stop_hook_active": False})
    assert stop == {}
    # Codex started cleanly, without Claude's variable (with it, _meta still wins: T371).
    env.pop("CLAUDE_CODE_HOST_SESSION_ID")
    who = mcp(workdir, env, INIT, call(2, "whoami", thread))
    shown = payload(who[2])
    assert (shown["role"], shown["host"], shown["hooks"]) == ("worker", "codex", "active")


def test_a_codex_worker_may_list_review_threads_but_not_archive_them(
    home: Home, fake: FakeCodex
) -> None:
    # A Codex worker's shell carries no Claude marker, so the command's own main-session check
    # does not see a session; the hook refuses the archiving (DN004 §3.5, T371 review r5 F12).
    thread, workdir, env = bound_worker(home, fake)
    env.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
    env.pop("CLAUDECODE", None)
    base = {"session_id": thread, "cwd": str(workdir), "turn_id": "t1", "model": "gpt-6-astra"}

    def bash(command: str) -> dict[str, Any]:
        body = {**base, "tool_name": "Bash", "tool_input": {"command": command}}
        return guard("PreToolUse", workdir, env, body)

    assert bash("tsw review threads") == {}
    # argparse takes an unambiguous abbreviation too (T371 review r6 F13)
    launcher = "python -- plugin/bin/tsw_launch.py"
    entries = ("tsw", "python -m tsw", launcher, "python -X utf8 -- plugin/bin/tsw_launch.py")
    for entry, flag in [(e, "--archive") for e in entries] + [("tsw", "--arch"), ("tsw", "--a")]:
        denied = bash(f"{entry} review threads {flag} --thread 019a-other")
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny", (entry, flag)
        reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
        assert "review threads --archive" in reason
    assert fake.requests("thread/archive") == []
