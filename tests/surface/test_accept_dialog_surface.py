"""The 验收对话框 (DN006 §8.10, T376) over HTTP: ``tsw status serve`` in its own process.

The server runs on this machine; the harness's orchestrator hands the lease back so the app may
write, which leaves no orchestrator to send the picks to (the delivery itself is covered by
tests/component/test_accept_dialog.py with a fake running inbox).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import CODEX_REVIEWED, FakeCodex, codex_harness, wait_done
from tests.machine_harness import Harness
from tests.surface.test_direct_surface import (  # pyright: ignore[reportPrivateUsage]
    App,
    _serve,
    handed_back,
)
from tsw import lease
from tsw.home import Home
from tsw.host.accept_dialog import tagged


@pytest.fixture
def h(home: Home) -> Harness:
    return Harness(home)


@pytest.fixture
def app(home: Home) -> Iterator[App]:
    yield from _serve("status", "serve")


def signed_in(app: App) -> None:
    status, headers, _ = app.request("GET", f"/?token={app.token}")
    assert status == 303
    app.cookie = headers["Set-Cookie"].split(";")[0]


def post(app: App, task: str, body: dict[str, Any], token: bool = True) -> tuple[int, Any]:
    headers = {"Origin": f"http://127.0.0.1:{app.port}"}
    if token:
        headers["X-TSW-Token"] = app.token
    status, _, raw = app.request("POST", f"/api/tasks/{task}/accept", body, headers)
    return status, json.loads(raw)


@pytest.mark.use_case("UC-DIRECT-015")
@pytest.mark.transition("T22")
def test_the_accept_dialog_over_http(h: Harness, app: App) -> None:
    worker = h.complete("T001")
    h.run(
        "follow_up_record",
        worker,
        task_id="T001",
        items=[{"title": "第一条", "detail": "说明"}, {"title": "第二条", "detail": "说明"}],
    )
    h.complete("T002")
    handed_back(h)
    # Read-only like the page: the cookie admits it.
    assert app.request("GET", "/api/tasks/T001/follow-ups")[0] == 403
    signed_in(app)
    status, _, raw = app.request("GET", "/api/tasks/T001/follow-ups")
    listed = json.loads(raw)
    assert status == 200 and [f["follow_up_id"] for f in listed["follow_ups"]] == [
        "F-T001-1",
        "F-T001-2",
    ]
    assert app.request("GET", "/api/tasks/T404/follow-ups")[0] == 404
    picks = [{"follow_up_id": "F-T001-1", "decision": "convert", "comment": "先做这个"}]
    body = {
        "revision": 1,
        "command_id": "acc-surface-01",
        "follow_ups_seen": ["F-T001-1", "F-T001-2"],
        "follow_ups": picks,
    }
    # The same admission as the other buttons: the page's token in the header.
    assert post(app, "T001", body, token=False)[0] == 403
    assert post(app, "T001", {**body, "follow_ups_seen": ["F-T001-1"]})[0] == 409
    assert h.status("T001") == "done"
    status, out = post(app, "T001", body)
    assert status == 200 and out["ok"] and h.status("T001") == "accepted"
    assert out["accept"]["event"] == "task.user_accepted"
    # Nobody holds the lease any more: the words are kept for 「重新发送」.
    assert out["message"]["state"] == "not_sent" and out["message"]["code"] == "no_orchestrator"
    assert out["words"].splitlines()[1] == "F-T001-1（第一条）转任务。备注：先做这个"
    assert "未选：F-T001-2" in out["words"]
    assert app.token not in json.dumps(out)
    # A retry: the first acceptance, not another one.
    status, again = post(app, "T001", body)
    assert status == 200 and again["duplicate"] is True
    accepted = [e for e in h.ledger.storage.read(since=0) if e.type == "task.user_accepted"]
    assert len(accepted) == 1 and accepted[0].data["user_source"]["channel"] == "status-app"
    # What the dialog never sends is refused.
    assert post(app, "T001", {**body, "command_id": "x"})[0] == 400
    # The plain button's body (no command_id) still accepts as before.
    status, _, raw = app.request(
        "POST",
        "/api/tasks/T002/accept",
        {"revision": 1},
        {"X-TSW-Token": app.token, "Origin": f"http://127.0.0.1:{app.port}"},
    )
    assert status == 200 and json.loads(raw)["event"] == "task.user_accepted"


@pytest.fixture
def fake_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCodex:
    """The stand-in ``codex``, on the PATH the Dashboard process is started with."""
    codex = FakeCodex(tmp_path / "fake-codex")
    for key, value in codex.env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", codex.path(os.environ["PATH"]))
    return codex


@pytest.mark.use_case("UC-DIRECT-015")
def test_the_picks_reach_a_codex_main_thread_over_http(
    home: Home, fake_codex: FakeCodex, app: App
) -> None:
    """T371 review r9 F15: on a Codex data directory the words become a turn of the main
    session's Codex thread, exactly as written; the page gets its id and the open command."""
    h = codex_harness(home, **CODEX_REVIEWED)
    worker = h.complete("T001")
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "一条", "detail": "说明"}])
    handed_back(h)
    signed_in(app)
    body = {
        "revision": 1,
        "command_id": "acc-codex-http",
        "follow_ups_seen": ["F-T001-1"],
        "follow_ups": [{"follow_up_id": "F-T001-1", "decision": "convert", "comment": ""}],
    }
    status, out = post(app, "T001", body)
    assert status == 200 and out["message"]["code"] == "no_orchestrator"
    assert "在 Codex 中打开" in out["message"]["reason"]
    thread = "019a-main-thread"
    actor = {"role": "orchestrator", "session_id": thread}
    h.ledger.commit(
        lease.acquire(thread, machine=lease.this_machine(), lease_minutes=60, actor=actor)
    )
    status, again = post(app, "T001", body)
    assert status == 200 and again["message"] == {
        "state": "sent",
        "session_id": thread,
        "href": None,
        "open": f"codex resume {thread}",
    }
    wait_done(home)
    [run] = fake_codex.execs()
    assert run["argv"][:3] == ["exec", "resume", thread]
    assert run["stdin"] == tagged("T001", "acc-codex-http", out["words"])
