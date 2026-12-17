"""Component tests for Dashboard worker threads with ``plugins.host_integration = copilot``
(CP012 §2.4, DN024, DN025, DN026).

Exercises the real ``ThreadingHTTPServer`` (``make_server``) so requests run on HTTP worker threads
that do NOT inherit the main thread's ``ContextVar``, verifying:
- acceptance dialog follow-up delivery & unsupported fallback;
- answering worker questions & hook progression;
- new-task delivery, spare pool omission (``needed: False``) & unsupported fallback;
- live config switching between hosts without restarting the server;
- Copilot ``userPromptSubmitted`` hook guidance for Dashboard messages.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.home import Home, init_home
from tsw.host import accept_dialog, new_task
from tsw.host.guard import run_hook
from tsw.host.status_app import StatusApp, make_server
from tsw.hosts.copilot import session_inbox
from tsw.machine.ask_user import dashboard_tagged
from tsw.plugins import registry, words

FAKE_GITHUB = Path(__file__).resolve().parents[3] / "fixtures" / "fake_github_app.py"
TOKEN = "copilot-dash-token-0123456789"


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def _copilot_settings() -> dict[str, Any]:
    settings: dict[str, Any] = dict(registry.host("copilot").default_config())
    settings["plugins"] = {**settings["plugins"], "human_channels": ["in-session"]}
    return settings


def _copilot_harness(home: Home) -> Harness:
    h = Harness(home, _copilot_settings())
    registry.host("copilot").render_instructions(home)
    return h


@pytest.fixture
def copilot_home(tmp_path: Path) -> Home:
    created, _ = init_home(tmp_path / "copilot-home", registry.host("copilot").text_slots())
    return created


def _request(
    port: int,
    method: str,
    path: str,
    *,
    cookie: str = "",
    body: dict[str, Any] | None = None,
    token: str = "",
) -> tuple[int, dict[str, str], bytes]:
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers: dict[str, str] = {"Origin": f"http://127.0.0.1:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-TSW-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> Any:
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def _serve(home: Home) -> Iterator[tuple[int, str]]:
    app = StatusApp(home, token=TOKEN)
    server = make_server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, _ = _request(app.port, "GET", f"/?token={TOKEN}")
        assert status == 303
        cookie = headers["Set-Cookie"].split(";")[0]
        yield app.port, cookie
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _wire_fake_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sessions: dict[str, Any]
) -> Path:
    state_file = tmp_path / "github-state.json"
    log_file = tmp_path / "github-log.jsonl"
    state_file.write_text(json.dumps({"sessions": sessions}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv(session_inbox.GITHUB_ENV, str(FAKE_GITHUB))
    monkeypatch.setenv("FAKE_GITHUB_STATE", str(state_file))
    monkeypatch.setenv("FAKE_GITHUB_LOG", str(log_file))
    return log_file


@pytest.mark.use_case("UC-DIRECT-009")
@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.use_case("UC-DIRECT-013")
@pytest.mark.use_case("UC-HOST-015")
def test_threaded_server_uses_copilot_host_for_accept_answer_and_new_task(
    copilot_home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Main thread has NO words adopted (simulates CLI ContextVar that worker threads don't inherit).
    assert words.current().name == "claude-code"
    h = _copilot_harness(copilot_home)
    worker = h.complete("T001")
    h.run(
        "follow_up_record",
        worker,
        task_id="T001",
        items=[{"title": "后续改进", "detail": "详细说明"}],
    )
    h.register("T002")
    h.plan("T002")
    asking_worker = h.dispatch("T002")
    q_id = h.run(
        "ask_user", asking_worker, task_id="T002", question="选哪个方案？", options=["A", "B"]
    )["events"][0]["data"]["request_id"]

    log_file = _wire_fake_github(
        tmp_path,
        monkeypatch,
        {
            "orch-1": {"id": "orch-1", "name": "TSW Main"},
            str(asking_worker.session_id): {"id": str(asking_worker.session_id), "name": "T002"},
        },
    )

    for port, cookie in _serve(copilot_home):
        # 1. Board & /api/spares: Copilot does not need spare sessions.
        status, _, page_bytes = _request(port, "GET", "/", cookie=cookie)
        assert status == 200
        page_html = page_bytes.decode("utf-8")
        assert 'id="new-task"' in page_html and 'class="nt-n' not in page_html
        for board in (page_html, copilot_home.path("views/STATUS.html").read_text("utf-8")):
            assert '调度租约：<a class="session" data-tsw-session="orch-1"' in board
            assert 'data-workdeck-session="orch-1" href="ghapp://sessions/orch-1"' in board
        status, _, raw = _request(port, "GET", "/api/spares", cookie=cookie)
        spares = json.loads(raw)
        assert status == 200 and spares["needed"] is False
        assert "GitHub Copilot app" in spares["hint"] and "Claude app" not in spares["hint"]

        # 2. Accept dialog follow-up delivery via Copilot github.exe (NOT Claude session_inbox!).
        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/T001/accept",
            cookie=cookie,
            token=TOKEN,
            body={
                "revision": 1,
                "command_id": "acc-copilot-01",
                "follow_ups_seen": ["F-T001-1"],
                "follow_ups": [
                    {"follow_up_id": "F-T001-1", "decision": "convert", "comment": "马上做"}
                ],
            },
        )
        accepted = json.loads(raw)
        assert status == 200 and accepted["ok"] is True
        assert accepted["message"]["state"] == "sent"
        assert accepted["message"]["href"] == "ghapp://sessions/orch-1"
        assert "Claude app" not in json.dumps(accepted, ensure_ascii=False)

        # 3. Answering worker question via Copilot github.exe + Copilot hook progression.
        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/T002/answer",
            cookie=cookie,
            token=TOKEN,
            body={"request_id": q_id, "text": "方案 A", "command_id": "ans-copilot-01"},
        )
        ans = json.loads(raw)
        assert status == 200 and ans["ok"] is True and ans["state"] == "sent"

        # 4. New task delivery via Copilot github.exe.
        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/new",
            cookie=cookie,
            token=TOKEN,
            body={"text": "修一个 bug", "command_id": "new-copilot-01"},
        )
        created = json.loads(raw)
        assert status == 200 and created["ok"] is True and created["state"] == "sent"
        assert created["href"] == "ghapp://sessions/orch-1"
        assert created["pool"]["needed"] is False

        # Verify all three messages reached the fake github.exe with the exact tags.
        entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(entries) == 3
        assert entries[0]["session"] == "orch-1"
        assert entries[0]["message"].startswith(
            "[TaskSteward Dashboard 验收 T001 acc-copilot-01]\n"
        )
        assert entries[1]["session"] == str(asking_worker.session_id)
        assert entries[1]["message"] == dashboard_tagged(q_id, "方案 A")
        assert entries[2]["session"] == "orch-1"
        assert entries[2]["message"] == new_task.tagged("new-copilot-01", "修一个 bug")

        # Simulate Copilot userPromptSubmitted hook receiving the delivered answer in the worker.
        hook_out = run_hook(
            "userPromptSubmitted",
            copilot_home,
            {"TSW_HOME": str(copilot_home.root), "TSW_HOST": "copilot"},
            json.dumps(
                {
                    "sessionId": str(asking_worker.session_id),
                    "cwd": str(copilot_home.root / "work" / "T002" / "a1"),
                    "prompt": entries[1]["message"],
                }
            ),
            "copilot",
        )
        assert "M-T002-1" in hook_out.stdout
        status, _, raw = _request(
            port,
            "GET",
            f"/api/tasks/T002/answer?request_id={q_id}&command_id=ans-copilot-01",
            cookie=cookie,
        )
        progress = json.loads(raw)
        assert (
            status == 200
            and progress["state"] == "received"
            and progress["message_id"] == "M-T002-1"
        )


@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.use_case("UC-DIRECT-013")
def test_threaded_server_returns_copilot_unsupported_and_not_running_wording(
    copilot_home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = _copilot_harness(copilot_home)
    worker = h.complete("T001")
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "一条", "detail": "说明"}])
    h.register("T002")
    h.plan("T002")
    asking = h.dispatch("T002")
    q_id = h.run("ask_user", asking, task_id="T002", question="确认？")["events"][0]["data"][
        "request_id"
    ]

    # Case 1: github.exe missing (TSW_COPILOT_GITHUB=off) -> UNSUPPORTED with Copilot wording.
    monkeypatch.setenv(session_inbox.GITHUB_ENV, "off")
    for port, cookie in _serve(copilot_home):
        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/T001/accept",
            cookie=cookie,
            token=TOKEN,
            body={
                "revision": 1,
                "command_id": "acc-unsup-01",
                "follow_ups_seen": ["F-T001-1"],
                "follow_ups": [{"follow_up_id": "F-T001-1", "decision": "dismiss", "comment": ""}],
            },
        )
        out = json.loads(raw)
        assert status == 200 and out["message"]["code"] == "unsupported"
        assert "GitHub Copilot app" in out["message"]["reason"]
        assert "Claude app" not in out["message"]["reason"]

        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/T002/answer",
            cookie=cookie,
            token=TOKEN,
            body={"request_id": q_id, "text": "好", "command_id": "ans-unsup-01"},
        )
        ans = json.loads(raw)
        assert status == 409 and ans["code"] == "unsupported"
        assert "GitHub Copilot app" in ans["message"] and "Claude app" not in ans["message"]

        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/new",
            cookie=cookie,
            token=TOKEN,
            body={"text": "新任务", "command_id": "new-unsup-01"},
        )
        created = json.loads(raw)
        assert status == 409 and created["code"] == "unsupported"
        assert "GitHub Copilot app" in created["message"] and "Claude app" not in created["message"]

        # Case 2: github.exe present, session absent -> not_running names GitHub Copilot app.
        _wire_fake_github(tmp_path, monkeypatch, {})
        status, _, raw = _request(
            port,
            "POST",
            "/api/tasks/new",
            cookie=cookie,
            token=TOKEN,
            body={"text": "新任务 2", "command_id": "new-notrun-01"},
        )
        not_run = json.loads(raw)
        assert status == 409 and not_run["code"] == "not_running"
        assert "GitHub Copilot app" in not_run["message"] and "Claude app" not in not_run["message"]


@pytest.mark.use_case("UC-DIRECT-009")
def test_board_revalidates_when_only_the_lease_link_adapter_changes(copilot_home: Home) -> None:
    _copilot_harness(copilot_home)
    app = StatusApp(copilot_home, token=TOKEN)
    old = app.board_version()
    assert app.page_response(if_none_match=old["etag"])[0] is None

    # Both adapters need no spares, but the CLI has no desktop link.
    path = copilot_home.path("config/task-steward.json")
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["roles"]["orchestrator"]["session"] = "copilot-cli"
    path.write_text(json.dumps(settings), encoding="utf-8")
    new = app.board_version()
    assert (new["seq"], new["spares"]) == (old["seq"], old["spares"])
    page, etag = app.page_response(if_none_match=old["etag"])
    assert etag == new["etag"] != old["etag"]
    assert page and '调度租约：<span class="session" data-tsw-session="orch-1"' in page


@pytest.mark.use_case("UC-HOST-015")
def test_threaded_server_picks_up_host_config_change_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching ``plugins.host_integration`` in config takes effect on the next HTTP request."""
    home, _ = init_home(tmp_path / "switch-home")
    h = Harness(home)
    h.complete("T001")
    monkeypatch.setenv(session_inbox.GITHUB_ENV, "off")

    for port, cookie in _serve(home):
        # Initially claude-code -> spares hint mentions Claude app.
        status, _, raw = _request(port, "GET", "/api/spares", cookie=cookie)
        assert status == 200 and "Claude app" in json.loads(raw)["hint"]

        # Update config on disk to copilot while the server stays running.
        cfg_path = home.root / "config" / "task-steward.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        plugins = cfg.setdefault("plugins", {})
        plugins["host_integration"] = "copilot"
        plugins["sessions"] = sorted({*plugins.get("sessions", []), "copilot-app"})
        cfg.setdefault("roles", {}).setdefault("orchestrator", {})["session"] = "copilot-app"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

        status, _, raw = _request(port, "GET", "/api/spares", cookie=cookie)
        data = json.loads(raw)
        assert status == 200 and data["needed"] is False
        assert "GitHub Copilot app" in data["hint"] and "Claude app" not in data["hint"]


@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.use_case("UC-HOST-015")
def test_copilot_orchestrator_hook_allows_direct_dispatch_for_dashboard_messages(
    copilot_home: Home,
) -> None:
    _copilot_harness(copilot_home)
    env = {"TSW_HOME": str(copilot_home.root), "TSW_HOST": "copilot"}
    accept_msg = accept_dialog.tagged(
        "T001", "acc-cp-0001", "T001 已在 Dashboard 中验收。follow-up："
    )
    out1 = json.loads(
        run_hook(
            "userPromptSubmitted",
            copilot_home,
            env,
            json.dumps(
                {"sessionId": "orch-1", "cwd": str(copilot_home.root), "prompt": accept_msg}
            ),
            "copilot",
        ).stdout
    )
    ctx1 = out1["additionalContext"]
    assert "Dashboard 验收对话框发来的 follow-up 选择" in ctx1
    assert "不能新建会话" not in ctx1 and "任何一轮都能新建会话" in ctx1

    new_msg = new_task.tagged("new-cp-0001", "实现一个新功能")
    out2 = json.loads(
        run_hook(
            "userPromptSubmitted",
            copilot_home,
            env,
            json.dumps({"sessionId": "orch-1", "cwd": str(copilot_home.root), "prompt": new_msg}),
            "copilot",
        ).stdout
    )
    ctx2 = out2["additionalContext"]
    assert "Dashboard 发来的新建任务" in ctx2
    assert "不能新建会话" not in ctx2 and "任何一轮都能新建会话" in ctx2
    # Keep registry import verified.
    assert registry.host("copilot").capabilities().dashboard_delivery is True
