"""Surface tests for CLI --worker and MCP worker/guidance tools (DN051)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.surface.test_follow_up_surface import mcp, result
from tests.surface.test_requirement_change_surface import INIT, MACHINE, call
from tsw import guidance, lease
from tsw.home import Home
from tsw.hosts.claude_code.integration import render_instructions
from tsw.ledger import Ledger

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "TSW_HOME": str(home),
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONUTF8": "1",
        "CLAUDE_SESSION_ID": "",
        "COPILOT_AGENT_SESSION_ID": "",
    }
    return subprocess.run(
        [sys.executable, "-m", "tsw", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


@pytest.mark.use_case("UC-GUIDE-001")
def test_cli_task_register_worker_flag(home: Home) -> None:
    bad = _run_cli(
        home.root,
        "task",
        "register",
        "--title",
        "bad",
        "--repo",
        "r",
        "--kind",
        "code",
        "--goal",
        "g",
        "--acceptance",
        "a",
        "--worker",
        "{not-json",
    )
    assert bad.returncode != 0

    ok_proc = _run_cli(
        home.root,
        "task",
        "register",
        "--task-id",
        "T010",
        "--title",
        "with worker",
        "--repo",
        "r",
        "--kind",
        "code",
        "--goal",
        "g",
        "--acceptance",
        "a",
        "--worker",
        json.dumps({"model": "gemini-4-neon", "effort": "high", "author_model": "gpt-6.3-astra"}),
        "--json",
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert json.loads(ok_proc.stdout)["task_id"] == "T010"


@pytest.mark.use_case("UC-GUIDE-001")
def test_mcp_worker_override_and_guidance_surface(home: Home) -> None:
    home.path("config/task-steward.json").write_text(
        json.dumps(
            {
                "version": 1,
                "repositories": {"demo": {"path": "~/src/demo"}},
                "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
                "model_guidance": guidance.default_gpt_preset(),
            }
        ),
        encoding="utf-8",
    )
    ledger = Ledger(home, machine=MACHINE)
    ledger.commit(
        lease.acquire(
            "orch-surface",
            machine=MACHINE,
            lease_minutes=1_000_000,
            actor={"role": "orchestrator", "session_id": "orch-surface", "machine": MACHINE},
        )
    )
    render_instructions(home)
    replies = mcp(
        home.root,
        "orch-surface",
        INIT,
        call(
            2,
            "task_register",
            task_id="T001",
            title="supervised code",
            repo="demo",
            kind="code",
            goal="g",
            acceptance=["a"],
            worker={
                "model": "gemini-4-neon",
                "effort": "high",
                "author_model": "gpt-6.3-astra",
            },
        ),
        call(3, "task_plan", task_id="T001", reason="ready"),
        call(4, "task_dispatch", task_id="T001", user_turn=True),
        call(5, "attempt_start", task_id="T001", purpose="dispatch", user_turn=True),
        call(6, "task_read", task_id="T001"),
        call(7, "context_task", task_id="T001"),
    )
    for rid in (2, 3, 4, 5, 6, 7):
        assert not replies[rid]["result"].get("isError"), replies[rid]

    start_payload = result(replies[5])
    assert start_payload["worker"] == {"model": "gemini-4-neon", "effort": "high"}

    read_payload = result(replies[6])
    assert read_payload["worker"]["model"] == "gemini-4-neon"
    assert read_payload["worker"]["author_model"] == "gpt-6.3-astra"

    ctx_payload = result(replies[7])
    assert ctx_payload["worker"]["model"] == "gemini-4-neon"
    assert ctx_payload["attempts"][0]["worker_model"] == "gemini-4-neon"
