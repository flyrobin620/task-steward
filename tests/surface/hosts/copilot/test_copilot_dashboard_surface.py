"""Surface tests for ``tsw status serve`` in its own process on a Copilot data directory
(CP012 §2.4, DN024, DN025, DN026).

Starts the real CLI process ``tsw status serve --no-open`` so the HTTP server runs in its own
process with real ``ThreadingHTTPServer`` worker threads, exercising both direct delivery through
the ``github.exe`` stand-in and the ``unsupported`` fallback when the CLI is unavailable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import ORCH, Harness
from tests.surface.test_direct_surface import (  # pyright: ignore[reportPrivateUsage]
    App,
    _serve,
    handed_back,
)
from tsw import lease
from tsw.home import Home, init_home
from tsw.hosts.copilot import session_inbox
from tsw.plugins import registry

FAKE_GITHUB = Path(__file__).resolve().parents[3] / "fixtures" / "fake_github_app.py"


def _copilot_harness(home: Home) -> Harness:
    settings: dict[str, Any] = dict(registry.host("copilot").default_config())
    settings["plugins"] = {**settings["plugins"], "human_channels": ["in-session"]}
    h = Harness(home, settings)
    registry.host("copilot").render_instructions(home)
    return h


def _lease_on_this_machine(h: Harness) -> None:
    """Move ``orch-1``'s lease to this machine so the separate ``tsw status serve`` process is
    admitted to record user acceptances while keeping ``orch-1`` as the active orchestrator."""
    handed_back(h)
    h.ledger.commit(
        lease.acquire("orch-1", machine=lease.this_machine(), lease_minutes=30, actor=ORCH.actor())
    )


def _signed_in(app: App) -> None:
    status, headers, _ = app.request("GET", f"/?token={app.token}")
    assert status == 303
    app.cookie = headers["Set-Cookie"].split(";")[0]


def _post(app: App, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    headers = {"Origin": f"http://127.0.0.1:{app.port}", "X-TSW-Token": app.token}
    status, _, raw = app.request("POST", path, body, headers)
    return status, json.loads(raw)


@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.use_case("UC-DIRECT-013")
@pytest.mark.use_case("UC-HOST-015")
def test_copilot_status_serve_delivers_and_never_falls_back_to_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = init_home(tmp_path / "copilot-home", registry.host("copilot").text_slots())
    monkeypatch.setenv("TSW_HOME", str(home.root))
    h = _copilot_harness(home)
    worker = h.complete("T001")
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "跟进项", "detail": "说明"}])
    h.register("T002")
    h.plan("T002")
    asking = h.dispatch("T002")
    q_id = h.run("ask_user", asking, task_id="T002", question="怎么做？", options=["X", "Y"])[
        "events"
    ][0]["data"]["request_id"]
    _lease_on_this_machine(h)

    state_file = tmp_path / "github-state.json"
    log_file = tmp_path / "github-log.jsonl"
    state_file.write_text(
        json.dumps(
            {
                "sessions": {
                    "orch-1": {"id": "orch-1", "name": "Main"},
                    str(asking.session_id): {"id": str(asking.session_id), "name": "T002"},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(session_inbox.GITHUB_ENV, str(FAKE_GITHUB))
    monkeypatch.setenv("FAKE_GITHUB_STATE", str(state_file))
    monkeypatch.setenv("FAKE_GITHUB_LOG", str(log_file))

    for app in _serve("status", "serve"):
        _signed_in(app)
        status, out = _post(
            app,
            "/api/tasks/T001/accept",
            {
                "revision": 1,
                "command_id": "acc-surf-cp-01",
                "follow_ups_seen": ["F-T001-1"],
                "follow_ups": [{"follow_up_id": "F-T001-1", "decision": "convert", "comment": ""}],
            },
        )
        assert status == 200 and out["message"]["state"] == "sent"
        assert out["message"]["href"] == "ghapp://sessions/orch-1"

        status, ans = _post(
            app,
            "/api/tasks/T002/answer",
            {"request_id": q_id, "text": "X", "command_id": "ans-surf-cp-01"},
        )
        assert status == 200 and ans["state"] == "sent"

        status, created = _post(
            app, "/api/tasks/new", {"text": "在 Copilot 新建任务", "command_id": "new-surf-cp-01"}
        )
        assert status == 200 and created["state"] == "sent"
        assert created["href"] == "ghapp://sessions/orch-1"

        lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 3
        assert "Claude app" not in json.dumps([out, ans, created], ensure_ascii=False)


@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.use_case("UC-DIRECT-013")
def test_copilot_status_serve_unsupported_when_github_cli_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home: Home
    home, _ = init_home(tmp_path / "copilot-home-unsup", registry.host("copilot").text_slots())
    monkeypatch.setenv("TSW_HOME", str(home.root))
    monkeypatch.setenv(session_inbox.GITHUB_ENV, "off")
    h = _copilot_harness(home)
    worker = h.complete("T001")
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "跟进项", "detail": "说明"}])
    _lease_on_this_machine(h)

    for app in _serve("status", "serve"):
        _signed_in(app)
        status, out = _post(
            app,
            "/api/tasks/T001/accept",
            {
                "revision": 1,
                "command_id": "acc-surf-unsup-01",
                "follow_ups_seen": ["F-T001-1"],
                "follow_ups": [{"follow_up_id": "F-T001-1", "decision": "defer", "comment": ""}],
            },
        )
        assert status == 200 and out["message"]["code"] == "unsupported"
        assert "GitHub Copilot app" in out["message"]["reason"]
        assert "Claude app" not in out["message"]["reason"]
