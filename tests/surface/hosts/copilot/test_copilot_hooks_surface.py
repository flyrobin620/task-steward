"""The Copilot app's hooks as the app runs them (CP006 §1, CP008 §2, T406): the PowerShell line of
tsw's personal hooks file and ``tsw_launch.py guard --host copilot`` as separate processes, fed a
recorded hook input (tests/fixtures/copilot) on stdin.

The app's ``preToolUse`` stops the tool when a hook fails, so every way the hook can break
(no Python, no data directory, unreadable input) must print ``{}`` and exit 0.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.copilot import payload
from tests.machine_harness import Harness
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
