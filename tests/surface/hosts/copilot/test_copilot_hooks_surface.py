"""The Copilot app's hooks as the app runs them (CP006 §1, CP008 §2, T406): the PowerShell line of
tsw's personal hooks file and ``tsw_launch.py guard --host copilot`` as separate processes, fed a
recorded hook input (tests/fixtures/copilot) on stdin.

The app's ``preToolUse`` stops the tool when a hook fails, so every way the hook can break
(no Python, no data directory, unreadable input) must print ``{}`` and exit 0.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.copilot import payload
from tests.machine_harness import Harness
from tests.support import child_env
from tests.surface.test_review_surface import bound_worker, fake_codex, mcp_call, wait_job
from tsw.home import Home
from tsw.hosts.copilot import install
from tsw.plugins import registry

pytestmark = [
    pytest.mark.use_case("UC-HOST-015"),
    pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell"),
]
LAUNCHER = Path(__file__).resolve().parents[4] / "plugin" / "bin" / "tsw_launch.py"


@pytest.fixture(autouse=True)
def copilot_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in ("COPILOT_AGENT_SESSION_ID", "COPILOT_SESSION_CWD", "TSW_HOST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))


def copilot_home(home: Home) -> Home:
    """A data directory of the Copilot host, rendered."""
    Harness(home, dict(registry.host("copilot").default_config()))
    registry.host("copilot").render_instructions(home)
    return home


@pytest.mark.use_case("UC-REVIEW-002")
def test_review_survives_copilot_mcp_exit_and_cli_resolves_the_worker(
    home: Home, tmp_path: Path
) -> None:
    codex, fake = fake_codex(tmp_path, ["echo-pass"])
    cwd = bound_worker(home, codex)
    env = child_env(
        TSW_HOST="copilot", COPILOT_AGENT_SESSION_ID="w-1", COPILOT_SESSION_CWD=str(cwd), **fake
    )
    started = mcp_call({"head": "draft"}, env, cwd)
    assert started["status"] == "starting"
    done = wait_job(started, env, cwd)
    assert done["reviewed_head"] == "draft"
    assert mcp_call({}, env, cwd, "review_status")["job_id"] == started["job_id"]


def run_line(line: str, body: object) -> subprocess.CompletedProcess[str]:
    """The hook command as the app runs its ``powershell`` entry: the input on stdin."""
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", line],
        input=body if isinstance(body, str) else json.dumps(body, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def guard(home: Path, event: str, body: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            *(sys.executable, "-X", "utf8", str(LAUNCHER), "guard", event),
            *("--host", "copilot", "--fallback", "{}", "--home", str(home)),
        ],
        input=json.dumps(body, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def owned_write(home: Home) -> dict[str, Any]:
    """The main session writing a file render generates: denied (CC-B2, CP008 §3)."""
    body = payload("preToolUse-create", worktree=home.root)
    body["toolArgs"] = {"path": str(home.root / "AGENTS.md"), "file_text": "x"}
    return body


def test_the_launcher_answers_in_the_apps_format(home: Home, tmp_path: Path) -> None:
    copilot_home(home)
    denied = guard(home.root, "preToolUse", owned_write(home))
    assert denied.returncode == 0, denied.stderr
    answer = json.loads(denied.stdout)
    assert (
        answer["permissionDecision"] == "deny" and "AGENTS.md" in answer["permissionDecisionReason"]
    )
    # No data directory: the app's "allow".
    missing = guard(tmp_path / "nowhere", "preToolUse", owned_write(home))
    assert missing.returncode == 0 and missing.stdout.strip() == "{}"


def test_the_hook_line_passes_tsws_answer_through_in_utf8(home: Home) -> None:
    copilot_home(home)
    line = install.powershell_line("preToolUse", home.root, sys.executable)
    done = run_line(line, owned_write(home))
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert answer["permissionDecision"] == "deny"
    assert "会话不能修改" in answer["permissionDecisionReason"]  # non-ASCII survives both ways
    allowed = payload("preToolUse-powershell", worktree=home.root)
    assert json.loads(run_line(line, allowed).stdout) == {}


def test_the_hook_line_allows_when_python_or_tsw_is_gone(home: Home, tmp_path: Path) -> None:
    copilot_home(home)
    gone = install.powershell_line("preToolUse", home.root, str(tmp_path / "no" / "python.exe"))
    done = run_line(gone, owned_write(home))
    assert done.returncode == 0 and done.stdout.strip() == "{}"
    nowhere = install.powershell_line(
        "preToolUse", home.root, sys.executable, checkout=tmp_path / "moved-checkout"
    )
    done = run_line(nowhere, owned_write(home))
    assert done.returncode == 0 and done.stdout.strip() == "{}"
    unreadable = run_line(install.powershell_line("preToolUse", home.root, sys.executable), "{")
    assert unreadable.returncode == 0 and unreadable.stdout.strip() == "{}"


def test_hooks_with_nothing_to_say_skip_python(home: Home, tmp_path: Path) -> None:
    copilot_home(home)
    # Python missing would not matter: the line answers before starting it.
    gone = str(tmp_path / "no" / "python.exe")
    post = install.powershell_line("postToolUse", home.root, gone)
    body = payload("preToolUse-powershell", worktree=home.root)
    assert run_line(post, body).stdout.strip() == "{}"
    meta = install.powershell_line("preMcpToolCall", home.root, sys.executable)
    other = {**payload("preMcpToolCall", worktree=home.root), "serverName": "workiq"}
    assert run_line(meta, other).stdout.strip() == "{}"
    mine = json.loads(run_line(meta, payload("preMcpToolCall", worktree=home.root)).stdout)
    assert mine["metaToUse"]["tsw/sessionId"] == "5e1f0c2a-0000-4000-8000-0000000000a1"


def test_pre_tool_use_line_starts_python_only_for_hooked_tools(home: Home, tmp_path: Path) -> None:
    """The default wiring emits native ``matcher`` (CP008 §5) AND keeps the PowerShell fallback
    filter so runtimes without ``matcher`` still start no Python for read, search, shell or MCP
    calls while always passing hooked tools and ``toolCalls`` batches."""
    copilot_home(home)
    marker = tmp_path / "started.txt"
    stand_in = tmp_path / "python.cmd"  # stands in for Python: records that it was started
    stand_in.write_bytes(f'@echo started>>"{marker}"\r\n@echo {{}}\r\n'.encode())
    entry = install.hooks_config(home.root, str(stand_in))["hooks"]["preToolUse"][0]
    assert entry["matcher"] == install.MATCHERS["preToolUse"]

    def started(body: dict[str, Any]) -> bool:
        marker.unlink(missing_ok=True)
        done = run_line(entry["powershell"], body)
        assert done.returncode == 0 and done.stdout.strip() == "{}", done.stderr
        return marker.exists()

    base = {"sessionId": "s-1", "cwd": str(home.root)}
    skipped = ("view", "grep", "glob", "powershell", "tsw-whoami", "workiq-fetch")
    for name in (*skipped, "create_pull_request"):
        assert not started({**base, "toolName": name, "toolArgs": {"path": "create"}}), name
    for name in ("edit", "create", "apply_patch", "create_session", "answer_session_input"):
        assert started({**base, "toolName": name, "toolArgs": {}}), name
    batch = {**base, "toolCalls": [{"id": "c1", "name": "view", "args": {}}]}
    assert started(batch)


def test_post_tool_use_line_captures_ask_user_and_pre_tool_use_denies_cc_b13(home: Home) -> None:
    copilot_home(home)
    post = install.powershell_line("postToolUse", home.root, sys.executable)
    ask_ok = {
        "sessionId": "orch-1",
        "cwd": str(home.root),
        "toolCallId": "call_s1",
        "toolName": "ask_user",
        "toolArgs": {"message": "确认？"},
        "toolResult": {"resultType": "success", "textResultForLlm": "User responded: 确认"},
    }
    res_ok = run_line(post, ask_ok)
    assert res_ok.returncode == 0, res_ok.stderr
    assert "main-session" in json.loads(res_ok.stdout)["additionalContext"]

    ask_cancel = {
        **ask_ok,
        "toolResult": {"resultType": "success", "textResultForLlm": "User cancelled the request."},
    }
    res_cancel = run_line(post, ask_cancel)
    assert res_cancel.returncode == 0, res_cancel.stderr
    assert "取消或跳过" in json.loads(res_cancel.stdout)["additionalContext"]

    pre = install.powershell_line("preToolUse", home.root, sys.executable)
    ask = {k: v for k, v in ask_ok.items() if k != "toolResult"}
    result = run_line(pre, ask)
    assert result.returncode == 0, result.stderr
    denial = json.loads(result.stdout)
    assert denial["permissionDecision"] == "deny" and "CC-B15" in denial["permissionDecisionReason"]
    assert json.loads(run_line(pre, {**ask, "toolName": "tsw-present_question"}).stdout) == {}
    peer = {
        "sessionId": "orch-1",
        "cwd": str(home.root),
        "toolCallId": "call_p1",
        "toolName": "answer_session_input",
        "toolArgs": {"project_session_id": "w1", "answer": "确认"},
    }
    res_peer = run_line(pre, peer)
    assert res_peer.returncode == 0, res_peer.stderr
    denied = json.loads(res_peer.stdout)
    assert denied["permissionDecision"] == "deny" and "CC-B13" in denied["permissionDecisionReason"]


def test_surface_pull_requests_session_files_and_mcp_stage_file(home: Home, tmp_path: Path) -> None:
    # Set up a Copilot data directory with a real bound worker and a work file to stage.
    copilot_dir = tmp_path / "cp-surface"
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)
    wt = tmp_path / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "t001", str(wt), "origin/main"],
        check=True,
    )

    cfg = dict(registry.host("copilot").default_config())
    cfg["repositories"] = {
        "demo": {"path": str(repo), "host_project": "proj-1", "base_ref": "origin/main"}
    }
    h = Harness(home, cfg)
    registry.host("copilot").render_instructions(home)
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    data = started["events"][0]["data"]
    sid = "5e1f0c2a-0000-4000-8000-0000000000b9"
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref=sid,
        brief_delivered=True,
        worktree={"path": str(wt), "branch": "t001"},
    )
    work_dir = home.root / "work" / "T001" / "a1"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "result.md").write_text("# Surface\n", encoding="utf-8")

    # 1. The real PowerShell hook leaves PRs and session files to the app.
    pre = install.powershell_line("preToolUse", home.root, sys.executable)
    env_run = {**os.environ, "COPILOT_HOME": str(copilot_dir)}

    def run_pre(body: dict[str, Any]) -> dict[str, Any]:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", pre],
            input=json.dumps(body, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_run,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    pr = run_pre(
        {
            "sessionId": sid,
            "cwd": str(wt),
            "toolCallId": "c_pr",
            "toolName": "create_pull_request",
            "toolArgs": {"title": "fix: x"},
        }
    )
    assert pr == {}
    batch = {
        "sessionId": sid,
        "cwd": str(wt),
        "toolCalls": [
            {"id": "c_pr", "name": "create_pull_request", "args": {}},
            {"id": "c_peer", "name": "answer_session_input", "args": {}},
        ],
    }
    assert "CC-B13" in run_pre(batch)["permissionDecisionReason"]

    own_file = copilot_dir / "session-state" / sid / "files" / "note.md"
    assert (
        run_pre(
            {
                "sessionId": sid,
                "cwd": str(wt),
                "toolCallId": "c_ok",
                "toolName": "create",
                "toolArgs": {"path": str(own_file), "file_text": "ok"},
            }
        )
        == {}
    )
    # Files outside the data directory are the app's and the user's (decision 0008): another
    # session's files/ too. tsw's own data and render's files are refused by path (CC-B1, CC-B2).
    other_file = copilot_dir / "session-state" / "other-sid" / "files" / "note.md"
    for path, rule in (
        (other_file, None),
        (wt / "src" / "a.py", None),
        (home.root / "work" / "T001" / "a1" / "result.md", None),
        (home.root / "ledger" / "events" / "x.jsonl", "CC-B1"),
        (home.root / "AGENTS.md", "CC-B2"),
        (home.root / ".github" / "skills" / "tsw-orchestrate" / "SKILL.md", "CC-B2"),
    ):
        answer = run_pre(
            {
                "sessionId": sid,
                "cwd": str(wt),
                "toolCallId": "c_write",
                "toolName": "create",
                "toolArgs": {"path": str(path), "file_text": "x"},
            }
        )
        if rule is None:
            assert answer == {}, (path, answer)
        else:
            assert answer["permissionDecision"] == "deny"
            assert answer["permissionDecisionReason"].startswith(rule), answer
    # Shell and read tools are not tsw's: allowed whatever they name.
    for name, args in (
        ("powershell", {"command": f"Set-Content {home.root / 'ledger' / 'x'} 1; git push"}),
        ("view", {"path": str(home.root / "ledger")}),
    ):
        call = {"sessionId": sid, "cwd": str(wt), "toolName": name, "toolArgs": args}
        assert run_pre(call) == {}

    # 2. Surface MCP stdio process invokes stage_file for worker and orchestrator (multi-task
    # asset isolation under files/<task>-<attempt>/, CP029 §2).
    run1 = home.root / "runs" / "T001" / "a1"
    (run1 / "img").mkdir(parents=True, exist_ok=True)
    (run1 / "img" / "chart.png").write_bytes(b"\x89PNG-T1")
    (run1 / "result.md").write_text("# T1\n![c](img/chart.png)\n", encoding="utf-8")
    run2 = home.root / "runs" / "T002" / "a1"
    (run2 / "img").mkdir(parents=True, exist_ok=True)
    (run2 / "img" / "chart.png").write_bytes(b"\x89PNG-T2")
    (run2 / "result.md").write_text("# T2\n![c](img/chart.png)\n", encoding="utf-8")

    orch_sid = "orch-surface-1"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "stage_file",
                "arguments": {"path": str(work_dir / "result.md")},
                "_meta": {"tsw/sessionId": sid, "tsw/cwd": str(wt)},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "stage_file",
                "arguments": {"path": "runs/T001/a1/result.md"},
                "_meta": {"tsw/sessionId": orch_sid, "tsw/cwd": str(home.root)},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "stage_file",
                "arguments": {"path": "runs/T002/a1/result.md"},
                "_meta": {"tsw/sessionId": orch_sid, "tsw/cwd": str(home.root)},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "present_question",
                "arguments": {"question": "开始？", "options": ["开始", "暂不开始"]},
                "_meta": {"tsw/sessionId": orch_sid, "tsw/cwd": str(home.root)},
            },
        },
    ]
    mcp_env = {
        **os.environ,
        "COPILOT_HOME": str(copilot_dir),
        "TSW_HOME": str(home.root),
        "TSW_HOST": "copilot",
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(LAUNCHER), "mcp"],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=mcp_env,
        cwd=str(wt),
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    card = next(item for item in lines if item.get("id") == 5)["result"]
    assert json.loads(card["content"][0]["text"]) == {
        "question": "开始？",
        "options": ["开始", "暂不开始"],
    }
    call_resp = next(item for item in lines if item.get("id") == 2)
    payload_out = json.loads(call_resp["result"]["content"][0]["text"])
    assert payload_out["relative_link"] == "result.md"
    assert "[result.md](result.md)（[workdeck](" in payload_out["markdown"]
    assert (copilot_dir / "session-state" / sid / "files" / "result.md").read_text(
        encoding="utf-8"
    ) == "# Surface\n"

    orch_r1 = json.loads(
        next(item for item in lines if item.get("id") == 3)["result"]["content"][0]["text"]
    )
    orch_r2 = json.loads(
        next(item for item in lines if item.get("id") == 4)["result"]["content"][0]["text"]
    )
    assert orch_r1["relative_link"] == "T001-a1/result.md"
    assert orch_r2["relative_link"] == "T002-a1/result.md"
    orch_files = copilot_dir / "session-state" / orch_sid / "files"
    assert (orch_files / "T001-a1" / "img" / "chart.png").read_bytes() == b"\x89PNG-T1"
    assert (orch_files / "T002-a1" / "img" / "chart.png").read_bytes() == b"\x89PNG-T2"
