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

    # F3: Retrying attempt_start with the same command_id after changing global model still
    # restores the original top-level worker from attempt.start_requested.
    retry_cmd = "start-idempotent-1"
    replies2 = mcp(
        home.root,
        "orch-surface",
        INIT,
        call(
            10,
            "task_register",
            task_id="T002",
            title="retry check",
            repo="demo",
            kind="code",
            goal="g",
            acceptance=["a"],
            worker={"model": "gemini-4-neon", "effort": "medium"},
        ),
        call(11, "task_plan", task_id="T002", reason="ready"),
        call(12, "task_dispatch", task_id="T002", user_turn=True),
        call(
            13,
            "attempt_start",
            task_id="T002",
            purpose="dispatch",
            user_turn=True,
            command_id=retry_cmd,
        ),
    )
    for rid in (10, 11, 12, 13):
        assert not replies2[rid]["result"].get("isError"), replies2[rid]
    assert result(replies2[13])["worker"] == {"model": "gemini-4-neon", "effort": "medium"}

    # Change global config before retrying the same command_id.
    cfg = json.loads(home.path("config/task-steward.json").read_text(encoding="utf-8"))
    cfg["roles"]["worker"] = {"model": "gpt-6.3-astra", "effort": "high"}
    home.path("config/task-steward.json").write_text(json.dumps(cfg), encoding="utf-8")

    # F8: MCP task_update (omit preserves, replace updates, {} clears + brief re-render) & retry.
    src_r1 = {
        "channel": "main-session",
        "principal": "owner",
        "message_ref": "m-upd-1",
        "text": "update goal only",
        "target": ["T001", 1, "change"],
    }
    src_r2 = {
        "channel": "main-session",
        "principal": "owner",
        "message_ref": "m-upd-2",
        "text": "clear worker override",
        "target": ["T001", 2, "change"],
    }
    replies3 = mcp(
        home.root,
        "orch-surface",
        INIT,
        call(
            20,
            "attempt_start",
            task_id="T002",
            purpose="dispatch",
            user_turn=True,
            command_id=retry_cmd,
        ),
        call(
            21,
            "task_update",
            task_id="T001",
            goal="g-r2",
            acceptance=["a"],
            user_source=src_r1,
        ),
        call(22, "task_read", task_id="T001"),
        call(
            23,
            "task_update",
            task_id="T001",
            goal="g-r3",
            acceptance=["a"],
            worker={},
            user_source=src_r2,
        ),
        call(24, "task_read", task_id="T001"),
    )
    for rid in (20, 21, 22, 23, 24):
        assert not replies3[rid]["result"].get("isError"), replies3[rid]
    assert result(replies3[20])["duplicate"] is True
    assert result(replies3[20])["worker"] == {"model": "gemini-4-neon", "effort": "medium"}
    # Omitting worker in task_update preserved override; passing {} cleared it & re-rendered brief.
    assert result(replies3[22])["worker"]["override"] == {
        "model": "gemini-4-neon",
        "effort": "high",
        "author_model": "gpt-6.3-astra",
    }
    assert result(replies3[24])["worker"]["override"] == {}
    brief_after = home.path("runs/T001/a1/brief.md").read_text(encoding="utf-8")
    assert "g-r3" in brief_after
    assert "安全与信任边界约束" not in brief_after


@pytest.mark.use_case("UC-GUIDE-001")
def test_copilot_host_worker_override_mirrors_model_and_effort_to_launch_options(
    home: Home,
) -> None:
    """Copilot host mirrors task worker model & effort (both != global) into launch_options."""
    from tsw.hosts.copilot.integration import render_instructions as render_copilot  # noqa: PLC0415

    home.path("config/task-steward.json").write_text(
        json.dumps(
            {
                "version": 1,
                "plugins": {
                    "host_integration": "copilot",
                    "sessions": ["copilot-app", "codex-app-server", "copilot-cli"],
                },
                "roles": {
                    "orchestrator": {"session": "copilot-app", "model": "gpt-6.1-sol"},
                    "worker": {
                        "session": "copilot-app",
                        "model": "gpt-6.3-astra",
                        "effort": "high",
                    },
                    "reviewer": {
                        "session": "copilot-cli",
                        "fallback_session": None,
                        "model": "gemini-4-neon",
                        "effort": "high",
                    },
                    "routine": {"session": "copilot-app", "model": "gpt-6.1-sol"},
                },
                "update": {"auto_on_app_close": False},
                "scheduling": {"prestart": {"enabled": False}, "spare": {"enabled": False}},
                "repositories": {"demo": {"path": "~/src/demo", "host_project": "proj-1"}},
                "model_guidance": guidance.default_gpt_preset(),
            }
        ),
        encoding="utf-8",
    )
    ledger = Ledger(home, machine=MACHINE)
    ledger.commit(
        lease.acquire(
            "orch-cp",
            machine=MACHINE,
            lease_minutes=1_000_000,
            actor={"role": "orchestrator", "session_id": "orch-cp", "machine": MACHINE},
        )
    )
    render_copilot(home)

    from tsw.config import load_config  # noqa: PLC0415
    from tsw.machine.base import Caller  # noqa: PLC0415
    from tsw.machine.runner import run_tool  # noqa: PLC0415

    cfg = load_config(home).require_valid()
    caller = Caller(role="orchestrator", session_id="orch-cp", machine=MACHINE)
    run_tool(
        ledger,
        cfg,
        caller,
        "task_register",
        {
            "task_id": "T050",
            "title": "copilot override",
            "repo": "demo",
            "kind": "code",
            "goal": "g",
            "acceptance": ["a"],
            "worker": {"model": "gemini-4-neon", "effort": "medium"},
        },
    )
    run_tool(ledger, cfg, caller, "task_plan", {"task_id": "T050", "reason": "ready"})
    run_tool(ledger, cfg, caller, "task_dispatch", {"task_id": "T050", "user_turn": True})
    started = run_tool(
        ledger,
        cfg,
        caller,
        "attempt_start",
        {"task_id": "T050", "purpose": "dispatch", "user_turn": True},
    )
    assert started["worker"] == {"model": "gemini-4-neon", "effort": "medium"}
    event_data = started["events"][0]["data"]
    assert event_data["launch_options"] == {
        "mode": "interactive",
        "model": "gemini-4-neon",
        "reasoning_effort": "medium",
    }
    with ledger.view() as conn:
        att = conn.execute(
            "SELECT worker_model, worker_effort FROM attempts WHERE task_id = 'T050'"
        ).fetchone()
    assert att["worker_model"] == "gemini-4-neon"
    assert att["worker_effort"] == "medium"


@pytest.mark.use_case("UC-GUIDE-001")
def test_cli_review_guidance_for_direct_cross_review(home: Home) -> None:
    """tsw review guidance resolves Rule B / Rule C for direct cross-review and honors switches."""
    home.path("config/task-steward.json").write_text(
        json.dumps(
            {
                "version": 1,
                "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
                "model_guidance": guidance.default_gpt_preset(),
            }
        ),
        encoding="utf-8",
    )
    for tid, kind, worker in (
        ("T201", "design", {"model": "gpt-6.3-astra"}),
        ("T202", "design", {"model": "gemini-4-neon"}),
        ("T203", "research", {"model": "gpt-6.3-astra"}),
    ):
        reg = _run_cli(
            home.root,
            "task",
            "register",
            "--task-id",
            tid,
            "--title",
            tid,
            "--repo",
            "r",
            "--kind",
            kind,
            "--goal",
            "g",
            "--acceptance",
            "a",
            "--worker",
            json.dumps(worker),
            "--json",
        )
        assert reg.returncode == 0, reg.stderr

    # Neon reviewing GPT design -> Rule B.
    neon_on_gpt = _run_cli(
        home.root, "review", "guidance", "T201", "--reviewer-model", "gemini-4-neon", "--json"
    )
    assert neon_on_gpt.returncode == 0, neon_on_gpt.stderr
    p1 = json.loads(neon_on_gpt.stdout)
    assert "过度防御与信任边界反审清单" in p1["guidance"]
    assert "评审边界约束" not in p1["guidance"]

    # GPT reviewing Neon design -> Rule C.
    gpt_on_neon = _run_cli(
        home.root, "review", "guidance", "T202", "--reviewer-model", "gpt-6.3-astra", "--json"
    )
    assert gpt_on_neon.returncode == 0, gpt_on_neon.stderr
    p2 = json.loads(gpt_on_neon.stdout)
    assert "评审边界约束" in p2["guidance"]
    assert "过度防御与信任边界反审清单" not in p2["guidance"]

    # Research task -> empty guidance.
    res_task = _run_cli(
        home.root, "review", "guidance", "T203", "--reviewer-model", "gemini-4-neon", "--json"
    )
    assert res_task.returncode == 0, res_task.stderr
    assert json.loads(res_task.stdout)["guidance"] == ""

    # Disabled model_guidance -> empty guidance.
    home.path("config/task-steward.json").write_text(
        json.dumps({"version": 1, "model_guidance": {"enabled": False, "series": {}}}),
        encoding="utf-8",
    )
    off = _run_cli(
        home.root, "review", "guidance", "T201", "--reviewer-model", "gemini-4-neon", "--json"
    )
    assert off.returncode == 0, off.stderr
    assert json.loads(off.stdout)["guidance"] == ""
