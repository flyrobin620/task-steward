"""The Dashboard's words to a Codex main session (DN006 §8.10, CX006 §13; T371 review r9).

The accept dialog's follow-up picks and 「新建任务」 go to the main session as the user's own
words. On a Codex data directory the main session is a Codex thread: the words become one turn
of it (``codex exec resume``, ``codex queue`` while the app holds the thread), exactly as written,
without tsw's session-message marker. ``codex`` is the stand-in ``tests/fixtures/fake_codex.py``
(simulated evidence); the Claude path is the inbox pipe, unchanged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import CODEX_REVIEWED, FakeCodex, codex_harness, wait_done
from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.home import Home
from tsw.host import accept_dialog, new_task, session_inbox
from tsw.host.guard import Guard, host_env
from tsw.host.status_app import StatusApp
from tsw.ledger import Ledger

ACCEPT = "UC-DIRECT-015"
NEW_TASK = "UC-SPARE-004"
TOKEN = "t" * 32
PICKS = [
    {"follow_up_id": "F-T001-1", "decision": "convert", "comment": "先做这个"},
    {"follow_up_id": "F-T001-2", "decision": "dismiss", "comment": ""},
]


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCodex:
    codex = FakeCodex(tmp_path / "fake-codex")
    for key, value in codex.env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", codex.path(os.environ["PATH"]))
    return codex


@pytest.fixture
def h(home: Home) -> Harness:
    h = codex_harness(home, **CODEX_REVIEWED)
    worker = h.complete("T001")
    items = [{"title": "第一条", "detail": "说明"}, {"title": "第二条", "detail": "说明"}]
    h.run("follow_up_record", worker, task_id="T001", items=items)
    return h


def app_for(home: Home) -> StatusApp:
    app = StatusApp(home, token=TOKEN)
    app.sessions_dir = session_inbox.sessions_dir()
    return app


def body(command: str, **extra: Any) -> dict[str, Any]:
    return {
        "revision": 1,
        "command_id": command,
        "follow_ups_seen": ["F-T001-1", "F-T001-2"],
        "follow_ups": PICKS,
        **extra,
    }


CODEX_LINK = {"session_id": "orch-1", "href": None, "open": "codex resume orch-1"}


@pytest.mark.use_case(ACCEPT)
def test_the_picks_go_to_the_codex_main_thread_as_the_users_words(
    h: Harness, fake: FakeCodex
) -> None:
    app = app_for(h.home)
    status, out = app.accept_with("T001", body("acc-codex-01"))
    assert status == 200 and h.status("T001") == "accepted"
    assert out["message"] == {"state": "sent", **CODEX_LINK}
    wait_done(h.home)
    [run] = fake.execs()
    assert run["argv"][:3] == ["exec", "resume", "orch-1"]
    # The main thread keeps its own model and permissions: no overrides.
    assert not any(a.startswith(("model", "sandbox_mode", "approval_policy")) for a in run["argv"])
    # Exactly the Dashboard's words with its own first-line marker; no session-message marker.
    assert run["stdin"] == accept_dialog.tagged("T001", "acc-codex-01", out["words"])
    assert "<tsw-session-message" not in run["stdin"]


@pytest.mark.use_case(ACCEPT)
def test_a_failed_delivery_is_sent_again_and_an_unknown_one_never_by_itself(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.host import codex_threads  # noqa: PLC0415

    app = app_for(h.home)
    monkeypatch.setenv("FAKE_CODEX_EXEC", "reject")
    status, out = app.accept_with("T001", body("acc-codex-02"))
    assert status == 200 and out["message"]["state"] == "not_sent"
    assert out["message"]["code"] == "not_running" and "codex" in out["message"]["reason"]
    assert "Claude" not in out["message"]["reason"]
    assert out["message"]["open"] == "codex resume orch-1"
    # 「重新发送」: nothing went out the first time, so the words go now.
    monkeypatch.setenv("FAKE_CODEX_EXEC", "ok")
    status, again = app.accept_with("T001", body("acc-codex-02"))
    assert status == 200 and again["duplicate"] is True
    assert again["message"]["state"] == "sent"
    wait_done(h.home, count=2)
    assert len(fake.execs()) == 2
    # The app holds the thread and the queue command does not answer in time: unknown.
    monkeypatch.setattr(codex_threads, "QUEUE_SECONDS", 1.0)
    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    monkeypatch.setenv("FAKE_CODEX_QUEUE", "hang")
    monkeypatch.setenv("FAKE_CODEX_QUEUE_SECONDS", "3")
    w3 = h.complete("T003")
    h.run("follow_up_record", w3, task_id="T003", items=[{"title": "一条", "detail": "说明"}])
    third = {
        "revision": 1,
        "command_id": "acc-codex-04",
        "follow_ups_seen": ["F-T003-1"],
        "follow_ups": [{"follow_up_id": "F-T003-1", "decision": "defer", "comment": ""}],
    }
    status, unknown = app.accept_with("T003", third)
    assert status == 200 and unknown["message"]["state"] == "unknown"
    # The stand-in logs the queue call once started; a loaded machine may end it first.
    sent = len(fake.queued())
    assert sent <= 1
    # Not sent again by itself: only the user's explicit resend would.
    status, later = app.accept_with("T003", third)
    assert later["message"]["state"] == "unknown" and len(fake.queued()) == sent


@pytest.mark.use_case(NEW_TASK)
def test_a_new_task_request_goes_to_the_codex_main_thread(h: Harness, fake: FakeCodex) -> None:
    app = app_for(h.home)
    request = {"text": "给仓库加一个 README", "command_id": "nt-codex-0001"}
    status, out = app.new_task(request)
    assert int(status) == 200 and out["state"] == "sent"
    assert {k: out[k] for k in CODEX_LINK} == CODEX_LINK
    wait_done(h.home)
    [run] = fake.execs()
    assert run["stdin"] == new_task.tagged("nt-codex-0001", "给仓库加一个 README")
    assert "<tsw-session-message" not in run["stdin"]


@pytest.mark.use_case(ACCEPT)
@pytest.mark.use_case(NEW_TASK)
def test_without_a_main_session_the_page_names_codex(home: Home, fake: FakeCodex) -> None:
    h = codex_harness(home)
    h.ledger.commit(lease.release("orch-1", machine=MACHINE, actor={"role": "orchestrator"}))
    status, out = app_for(home).new_task({"text": "x", "command_id": "nt-codex-0002"})
    assert int(status) == 409 and "在 Codex 中打开" in out["message"]
    assert fake.execs() == []


def codex_hook(h: Harness, prompt: str) -> str:
    payload = {"session_id": "orch-1", "cwd": str(h.home.root), "prompt": prompt}
    g = Guard(h.home, host_env(dict(os.environ), payload, "codex"), payload)
    g.machine = MACHINE
    g.ledger = Ledger(h.home, clock=h.clock, machine=MACHINE)
    out = g.run("UserPromptSubmit")
    assert out is not None
    return str(out["hookSpecificOutput"]["additionalContext"])


@pytest.mark.use_case("UC-CODEX-003")
def test_dashboard_messages_tell_a_codex_main_session_to_dispatch_with_session_launch(
    home: Home,
) -> None:
    """r9 F16: no user-turn limit on Codex: the hint names attempt_start → session_launch."""
    h = codex_harness(home)
    accept = codex_hook(h, accept_dialog.tagged("T001", "acc-codex-05", "F-T001-1 转任务"))
    request = codex_hook(h, new_task.tagged("nt-codex-0003", "新任务"))
    for text in (accept, request):
        assert "session_launch" in text
        assert "备用会话" in text  # "不用备用会话"
        assert "不能新建会话" not in text
    assert "acc-codex-05" in accept and "nt-codex-0003" in request


def test_the_claude_path_is_the_inbox_and_its_link(home: Home) -> None:
    """The Claude data directory keeps the inbox pipe and the app's address (unchanged)."""
    from tsw.host import main_delivery  # noqa: PLC0415

    h = Harness(home)
    assert main_delivery.link(h.config, "local_1") == {
        "session_id": "local_1",
        "href": "claude://claude.ai/epitaxy/local_1",
    }
    assert main_delivery.open_main(h.config) == "在 Claude app 中打开数据目录中的会话（主会话）"
    out = main_delivery.deliver(home, h.config, "local_1", "x", session_inbox.sessions_dir())
    assert out.state == "not_running" and out.link["href"].startswith("claude://")
    assert json.dumps(out.link).count("open") == 0
