"""Unit tests for GitHub Copilot app Dashboard delivery (CP012 §2.4)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tsw.host import delivery
from tsw.hosts.copilot import session_inbox
from tsw.plugins import registry, words

pytestmark = pytest.mark.use_case("UC-HOST-015")
FAKE_GITHUB = Path(__file__).resolve().parents[3] / "fixtures" / "fake_github_app.py"


def _setup_fake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]
) -> tuple[Path, Path]:
    state_file = tmp_path / "github-state.json"
    log_file = tmp_path / "github-log.jsonl"
    state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv(session_inbox.GITHUB_ENV, str(FAKE_GITHUB))
    monkeypatch.setenv("FAKE_GITHUB_STATE", str(state_file))
    monkeypatch.setenv("FAKE_GITHUB_LOG", str(log_file))
    return state_file, log_file


def test_command_resolution_respects_env_localappdata_and_off(tmp_path: Path) -> None:
    assert session_inbox.command({session_inbox.GITHUB_ENV: "off"}) is None
    assert session_inbox.command({session_inbox.GITHUB_ENV: "none"}) is None
    assert session_inbox.command({session_inbox.GITHUB_ENV: ""}) is None
    py_cmd = session_inbox.command({session_inbox.GITHUB_ENV: str(FAKE_GITHUB)})
    assert py_cmd is not None and py_cmd[-1] == str(FAKE_GITHUB) and "-X" in py_cmd
    exe = tmp_path / "Programs" / "GitHub Copilot" / "github.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert session_inbox.command({"LOCALAPPDATA": str(tmp_path), "PATH": ""}) == [str(exe)]
    assert session_inbox.command({"LOCALAPPDATA": str(tmp_path / "missing"), "PATH": ""}) is None


def test_deliver_returns_unsupported_when_cli_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(session_inbox.GITHUB_ENV, "off")
    with words.using(registry.host("copilot")):
        assert session_inbox.targets("sess-1") == []
        outcome = session_inbox.deliver("sess-1", "hello")
    assert outcome.state == delivery.UNSUPPORTED
    assert "GitHub Copilot app" in outcome.detail
    assert "Claude" not in outcome.detail


def test_targets_and_deliver_through_standin_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, log = _setup_fake(
        tmp_path,
        monkeypatch,
        {
            "sessions": {
                "proj-1": {"id": "sess-active-1", "name": "Main", "archived": False},
                "sess-active-1": {"id": "sess-active-1", "name": "Main", "archived": False},
                "sess-archived": {"id": "sess-archived", "name": "Old", "archived": True},
            }
        },
    )
    with words.using(registry.host("copilot")):
        found = session_inbox.targets("proj-1")
        assert len(found) == 1 and found[0].session_id == "sess-active-1"
        assert session_inbox.targets("sess-archived") == []
        assert session_inbox.targets("missing") == []

        # Leading dash in message stays safe behind `--`.
        outcome = session_inbox.deliver("proj-1", "-leading-dash\n第二行")
        assert outcome.state == "written"
        sent = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert len(sent) == 1
        assert sent[0]["session"] == "sess-active-1"
        assert sent[0]["message"] == "-leading-dash\n第二行"
        assert "--" in sent[0]["argv"]

        # Archived or missing session returns not_running without calling send.
        assert session_inbox.deliver("sess-archived", "hi").state == "not_running"
        assert session_inbox.deliver("missing", "hi").state == "not_running"
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def test_deliver_distinguishes_unknown_unsupported_not_running_and_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_file, _ = _setup_fake(
        tmp_path,
        monkeypatch,
        {"sessions": {"s1": {"id": "s1", "name": "S1"}}, "send_stdout": "unexpected"},
    )
    with words.using(registry.host("copilot")):
        # Exit 0 without receipt -> unknown (never auto-retry).
        assert session_inbox.deliver("s1", "msg").state == "unknown"

        # Timeout during send -> unknown (status finishes quickly, send sleeps past timeout).
        monkeypatch.setattr(session_inbox, "TIMEOUT_SECONDS", 1.5)
        state_file.write_text(
            json.dumps({"sessions": {"s1": {"id": "s1"}}, "send_sleep": 3.5}), encoding="utf-8"
        )
        assert session_inbox.deliver("s1", "msg").state == "unknown"
        monkeypatch.setattr(session_inbox, "TIMEOUT_SECONDS", 5.0)

        # Older CLI without session subcommand -> unsupported.
        state_file.write_text(
            json.dumps(
                {"status_error": {"rc": 2, "stderr": "error: unrecognized subcommand 'session'"}}
            ),
            encoding="utf-8",
        )
        assert session_inbox.deliver("s1", "msg").state == delivery.UNSUPPORTED

        # Explicit refusal on send -> failed.
        state_file.write_text(
            json.dumps(
                {
                    "sessions": {"s1": {"id": "s1"}},
                    "send_error": {"rc": 1, "stderr": "permission denied"},
                }
            ),
            encoding="utf-8",
        )
        outcome = session_inbox.deliver("s1", "msg")
        assert outcome.state == "failed" and "permission denied" in outcome.detail

        # Unclassified non-zero exit cannot prove non-delivery -> unknown.
        state_file.write_text(
            json.dumps(
                {
                    "sessions": {"s1": {"id": "s1"}},
                    "send_error": {"rc": 1, "stderr": "unexpected crash after write"},
                }
            ),
            encoding="utf-8",
        )
        crashed = session_inbox.deliver("s1", "msg")
        assert crashed.state == "unknown" and "退出码 1" in crashed.detail

        # Embedded NUL byte is rejected cleanly before invoking subprocess.
        assert session_inbox.targets("s1\x00bad") == []
        nul_msg = session_inbox.deliver("s1", "hello\x00world")
        assert nul_msg.state == "failed" and "NUL" in nul_msg.detail
        nul_id = session_inbox.deliver("s1\x00bad", "hello")
        assert nul_id.state == "failed" and "NUL" in nul_id.detail
