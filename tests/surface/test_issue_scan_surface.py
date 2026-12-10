"""Surface tests for GitHub issue scanning, claiming and handling over stdio MCP (DN050)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_issue_scan import FakeGhApi
from tests.support import child_env, run_json, slack
from tests.surface.test_follow_up_surface import result
from tests.surface.test_requirement_change_surface import INIT, LIST, MACHINE, ORCH, call, ok

UC = "UC-ROUTINE-004"


def _mcp_with_env(
    cwd: Path, env: dict[str, str], *requests: dict[str, Any]
) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "tsw", "mcp"],
        cwd=cwd,
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=slack(60),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


@pytest.mark.use_case(UC)
def test_issue_scan_claim_and_handle_over_stdio_mcp(tmp_path: Path) -> None:
    code, out = run_json("init")
    assert code == 0
    home = Path(out["home"])
    (home / "config" / "task-steward.json").write_text(
        json.dumps(
            {
                "version": 1,
                "repositories": {
                    "example-app": {
                        "provider": "github",
                        "host": "github.com",
                        "repository": "example-org/example-app",
                        "issues": {
                            "watch": True,
                            "every_minutes": 60,
                            "since": "2026-12-10T00:00:00Z",
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_json("lease", "acquire", "--session", "orch-1", "--machine", MACHINE)[0] == 0
    begun = ok("routine_start", ORCH, user_turn=True)
    ok("routine_bind", ORCH, generation=begun["events"][0]["data"]["generation"], session_id="r-1")

    fake = FakeGhApi(
        tmp_path,
        {
            "login": "dev-user",
            "issues": [
                {
                    "number": 92,
                    "state": "open",
                    "title": 'Default select "只看运行中" in one machine view.',
                    "user": {"login": "alice"},
                    "created_at": "2026-12-10T07:17:00Z",
                    "html_url": "https://github.com/example-org/example-app/issues/92",
                    "labels": [],
                    "comments": 0,
                    "body": "Please default select running.",
                }
            ],
            "comments": {},
        },
    )
    base_path = str(fake.dir) + os.pathsep + os.environ.get("PATH", "")

    # 1) Routine session discovers #92 via stdio MCP and does NOT expose orchestrator issue tools.
    routine_env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="r-1",
        PATH=base_path,
        FAKE_GH_STATE=str(fake.state_path),
    )
    r_replies = _mcp_with_env(
        home / "routine",
        routine_env,
        INIT,
        LIST,
        call(2, "routine_board"),
        call(3, "routine_run", job_id="issue-scan", repo="example-app"),
        call(4, "routine_run", job_id="issue-scan", repo="example-app"),
    )
    r_tools = {t["name"] for t in r_replies[1]["result"]["tools"]}
    assert "issue_claim" not in r_tools and "issue_handle" not in r_tools
    (job,) = [j for j in result(r_replies[2])["jobs"] if j["job_id"] == "issue-scan"]
    assert job["run"] == {"job_id": "issue-scan", "repo": "example-app"}
    scan1 = result(r_replies[3])
    assert scan1["forward"]["send"] is True
    assert scan1["forward"]["session_id"] == "orch-1"
    assert "#92" in scan1["forward"]["message"]
    scan2 = result(r_replies[4])
    assert scan2["events"] == [] and scan2["forward"]["send"] is False

    # 2) Orchestrator claims #92, registers task, handles it, and sees brief injection.
    orch_env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="orch-1",
        PATH=base_path,
        FAKE_GH_STATE=str(fake.state_path),
    )
    workdir = tmp_path / "wt"
    workdir.mkdir()
    o_replies = _mcp_with_env(
        home,
        orch_env,
        INIT,
        LIST,
        call(2, "attention"),
        call(3, "issue_claim", repo="example-app", number=92),
        call(
            4,
            "task_register",
            task_id="T001",
            title="[example-app] Default select running",
            repo="example-app",
            kind="code",
            goal="From issue #92",
            acceptance=["done"],
        ),
        call(5, "issue_handle", repo="example-app", number=92, outcome="task", task_id="T001"),
        call(6, "attention"),
        call(7, "task_plan", task_id="T001", reason="无依赖"),
        call(8, "task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True),
    )
    o_tools = {t["name"] for t in o_replies[1]["result"]["tools"]}
    assert {"issue_claim", "issue_handle"} <= o_tools
    assert result(o_replies[2])["issues"][0]["number"] == 92
    assert result(o_replies[3])["status"] == "claimed"
    assert result(o_replies[5])["events"][0]["type"] == "routine.issue_handled"
    assert result(o_replies[6])["issues"] == []

    brief = (home / "runs" / "T001" / "a1" / "brief.md").read_text(encoding="utf-8")
    assert "## 关联 GitHub issue" in brief
    assert "example-org/example-app#92" in brief
    assert "Closes https://github.com/example-org/example-app/issues/92" in brief
