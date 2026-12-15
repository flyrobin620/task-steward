"""Review threads archived on ``submit`` over MCP, and ``tsw review threads`` (DN042).

Both run as separate processes against a stand-in ``codex app-server`` that keeps the user's
Codex threads in a file (``FAKE_CODEX_THREADS``), as codex-cli 0.163.0 did in the T372 probes.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import ORCH, Harness
from tests.support import REPO_ROOT, child_env, run_tsw, slack
from tests.surface.test_review_surface import wait_job
from tsw import lease
from tsw.home import Home
from tsw.machine.base import Caller

pytestmark = pytest.mark.use_case("UC-REVIEW-005")

FAKE = REPO_ROOT / "tests" / "fixtures" / "fake_codex_app_server.py"
WORKER = Caller("worker", "w-1", "m1")


def fake_codex(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    wrapper = tmp_path / "codex.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    (tmp_path / "answers.json").write_text(json.dumps(["echo-pass"]), encoding="utf-8")
    store = tmp_path / "threads.json"
    return (
        wrapper,
        store,
        {
            "FAKE_CODEX_ANSWERS": str(tmp_path / "answers.json"),
            "FAKE_CODEX_LOG": str(tmp_path / "codex.log"),
            "FAKE_CODEX_THREADS": str(store),
        },
    )


def mcp_call(name: str, arguments: dict[str, Any], env: dict[str, str], cwd: Path) -> Any:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"), "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(json.loads(proc.stdout)["result"]["content"][0]["text"])


def test_submit_over_mcp_archives_the_review_thread_in_codex(home: Home, tmp_path: Path) -> None:
    codex, store, fake_env = fake_codex(tmp_path)
    h = Harness(home, {"roles": {"reviewer": {"executable": str(codex)}}})
    h.register("T001", kind="research")
    h.plan("T001")
    workdir = home.root / "work" / "T001" / "a1"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1", **fake_env)

    started = mcp_call("review_run", {"head": "draft-1", "notes": "n"}, env, workdir)
    reviewed = wait_job(started, env, workdir)
    assert reviewed["verdict"] == "pass"
    thread = reviewed["thread_id"]
    kept = json.loads(store.read_text(encoding="utf-8"))[thread]
    assert (kept["originator"], kept["archived"]) == ("tsw-review", False)  # kept for round 2

    worker = Caller("worker", "w-1", "m1")
    h.run("review_triage", worker, task_id="T001", round=1, items=[])
    h.run("review_decide", worker, task_id="T001", round=1, decision="finalize", head="draft-1")
    (workdir / "result.md").write_text("# 报告", encoding="utf-8")
    (workdir / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    submitted = mcp_call(
        "submit",
        {
            "head": "draft-1",
            "report_md": "work/T001/a1/result.md",
            "report_html": "work/T001/a1/result.html",
            "worktree_clean": True,
        },
        env,
        workdir,
    )
    assert submitted["events"][0]["type"] == "worker.submitted"
    assert submitted["review_threads"]["counts"] == {"archived": 1}
    assert json.loads(store.read_text(encoding="utf-8"))[thread]["archived"] is True
    record = home.root / "runs" / "T001" / "a1" / "review" / "threads.json"
    assert json.loads(record.read_text(encoding="utf-8"))["threads"][thread]["status"] == "archived"


def test_review_threads_lists_then_archives_from_the_command_line(
    home: Home, tmp_path: Path
) -> None:
    codex, store, fake_env = fake_codex(tmp_path)
    Harness(home, {"roles": {"reviewer": {"executable": str(codex)}}})
    old = int(time.time()) - 86_400
    rows = {
        "t-a": {"originator": "tsw-review", "cwd": "C:/x/work/T7/a1"},
        "t-b": {"originator": "tsw-review", "cwd": "C:/y/work/T8/a1"},
        "t-c": {"originator": "tsw-review", "cwd": "C:/y/work/T9/a1"},
        "t-mine": {"originator": "Codex Desktop", "cwd": "C:/z"},
    }
    store.write_text(
        json.dumps(
            {
                k: {**v, "createdAt": old, "updatedAt": old, "archived": False}
                for k, v in rows.items()
            }
        ),
        encoding="utf-8",
    )
    env = child_env(**fake_env)
    listed = run_tsw("review", "threads", "--json", env=env)
    assert listed.returncode == 0, listed.stderr
    out = json.loads(listed.stdout)
    assert (out["unarchived"], out["to_archive"]) == (3, 3)
    assert {t["thread_id"] for t in out["threads"]} == {"t-a", "t-b", "t-c"}
    assert not any(v["archived"] for v in json.loads(store.read_text(encoding="utf-8")).values())

    # The user confirmed the list saved from the listing; archiving takes only those.
    saved = tmp_path / "confirmed.json"
    saved.write_text(listed.stdout, encoding="utf-8")
    done = run_tsw("review", "threads", "--archive", "--from", str(saved), "--json", env=env)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)["result"]
    assert result == {"archived": 3, "not_found": 0, "failed": 0, "unconfirmed": 0}
    state = json.loads(store.read_text(encoding="utf-8"))
    assert {k: v["archived"] for k, v in state.items()} == {
        "t-a": True,
        "t-b": True,
        "t-c": True,
        "t-mine": False,
    }
