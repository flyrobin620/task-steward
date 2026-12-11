"""The Dashboard's 验收对话框 (DN024, T376) through the real app, tools, ledger and hooks.

The acceptance is recorded as the user on the ``status-app`` channel; the follow-up picks go to the
orchestrator's inbox as the user's words. The host's session registry and inboxes are fakes in the
test's own ``CLAUDE_CONFIG_DIR`` (tests/fixtures/fake_inbox.py).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.fake_inbox import FakeInbox
from tests.machine_harness import MACHINE, ORCH, Harness
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import accept_dialog
from tsw.host.identity import SESSION_ENV
from tsw.host.status_app import StatusApp
from tsw.hosts.claude_code import session_inbox
from tsw.hosts.claude_code.hooks import Guard
from tsw.machine.ask_user import dashboard_accept
from tsw.machine.base import Caller

ACCEPT = "UC-DIRECT-015"
TOKEN = "t" * 32


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hooks run on the machine that holds the lease (the harness's)."""
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


@pytest.fixture
def inboxes() -> Iterator[Callable[[str], FakeInbox]]:
    made: list[FakeInbox] = []

    def make(session: str) -> FakeInbox:
        found = FakeInbox(session_inbox.sessions_dir(), session, pid=6000 + len(made))
        made.append(found)
        return found

    yield make
    for found in made:
        found.close()


def done_with_follow_ups(h: Harness, n: int = 3) -> Caller:
    """T001 waits for the user's acceptance with ``n`` open follow-ups its worker recorded."""
    worker = h.complete("T001")
    items = [
        {"title": f"第 {i} 条", "detail": "说明\n" * (i + 1), "kind": "remaining"}
        for i in range(1, n + 1)
    ]
    if n:
        h.run("follow_up_record", worker, task_id="T001", items=items)
    return worker


def app_for(home: Home) -> StatusApp:
    app = StatusApp(home, token=TOKEN)
    app.sessions_dir = session_inbox.sessions_dir()
    return app


def body(
    command: str, picks: list[dict[str, Any]], seen: list[str] | None = None, **extra: Any
) -> dict[str, Any]:
    ids = seen if seen is not None else ["F-T001-1", "F-T001-2", "F-T001-3"]
    return {
        "revision": 1,
        "command_id": command,
        "follow_ups_seen": ids,
        "follow_ups": picks,
        **extra,
    }


PICKS = [
    {"follow_up_id": "F-T001-1", "decision": "convert", "comment": "和 F-T001-3 合并成一个任务"},
    {"follow_up_id": "F-T001-2", "decision": "dismiss", "comment": ""},
    {"follow_up_id": "F-T001-3", "decision": None, "comment": ""},
]


def accepted(h: Harness) -> list[Any]:
    return [e for e in h.ledger.storage.read(since=0) if e.type == "task.user_accepted"]


@pytest.mark.use_case(ACCEPT)
@pytest.mark.transition("T22")
@pytest.mark.transition("G-USER")
def test_the_dialog_accepts_and_sends_the_picks_to_the_orchestrator(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home)
    done_with_follow_ups(h)
    app = app_for(home)
    listed = app.follow_ups("T001")
    assert listed["ok"] and listed["status"] == "done" and listed["revision"] == 1
    assert [f["follow_up_id"] for f in listed["follow_ups"]] == ["F-T001-1", "F-T001-2", "F-T001-3"]
    first = listed["follow_ups"][0]
    assert first["kind_label"] == "未完成" and first["recorded_by"].startswith("worker")
    assert app.follow_ups("T999")["ok"] is False
    main = inboxes("orch-1")
    status, out = app.accept_with("T001", body("acc-0000001", PICKS))
    assert status == 200 and out["ok"] and out["duplicate"] is False
    assert out["message"]["state"] == "sent" and out["message"]["session_id"] == "orch-1"
    assert out["counts"] == {"convert": 1, "dismiss": 1, "defer": 0}
    # The acceptance: the user on status-app, the page's revision, as the plain button.
    assert h.status("T001") == "accepted"
    [event] = accepted(h)
    source = event.data["user_source"]
    assert source["channel"] == "status-app" and source["target"] == ["T001", 1, "accept"]
    assert source["message_ref"].startswith("status-app:")
    assert event.actor == {"role": "user"}
    assert out["accept"]["sequence"] == event.sequence
    # The words: the user's picks, the comment verbatim, the rest listed as not picked.
    [sent] = main.wait(1)
    assert sent["from"] == "tsw-dashboard"
    content = sent["message"]["content"]
    assert content == accept_dialog.tagged("T001", "acc-0000001", out["words"])
    assert dashboard_accept(content) == ("T001", "acc-0000001")
    assert out["words"].splitlines() == [
        f"T001 已在 Dashboard 中验收（revision 1，账本序号 {event.sequence}）。follow-up：",
        "F-T001-1（第 1 条）转任务。备注：和 F-T001-3 合并成一个任务",
        "F-T001-2（第 2 条）驳回",
        "未选：F-T001-3",
    ]
    # The app records nothing about the follow-ups: the orchestrator does.
    assert {r["status"] for r in h.query("SELECT status FROM follow_ups")} == {"open"}
    # The same submission again: the first result, nothing recorded or written twice.
    status, again = app.accept_with("T001", body("acc-0000001", PICKS))
    assert status == 200 and again["duplicate"] is True and again["message"]["state"] == "sent"
    assert len(accepted(h)) == 1 and len(main.wait(2, timeout=1)) == 1
    # The same command_id with other picks is refused.
    other = [{"follow_up_id": "F-T001-1", "decision": "defer", "comment": ""}]
    status, reused = app.accept_with("T001", body("acc-0000001", other))
    assert status == 409 and reused["code"] == "command_reused"


@pytest.mark.use_case(ACCEPT)
@pytest.mark.transition("T22")
def test_without_picks_or_follow_ups_only_the_acceptance_is_recorded(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home)
    done_with_follow_ups(h, 0)
    main = inboxes("orch-1")
    app = app_for(home)
    assert app.follow_ups("T001")["follow_ups"] == []
    status, out = app.accept_with("T001", body("acc-0000002", [], seen=[]))
    assert status == 200 and out["message"] == {"state": "none"} and out["words"] == ""
    assert h.status("T001") == "accepted"
    assert main.wait(1, timeout=1) == []
    # Comments alone are sent; a pick-less blank entry is not a pick.
    h.complete("T002")
    blank = [{"follow_up_id": "F-T001-1", "decision": None, "comment": "   "}]
    status, _ = app.accept_with(
        "T002", {**body("acc-0000003", blank, seen=[]), "follow_ups_seen": []}
    )
    assert status == 400  # an id the page did not list


@pytest.mark.use_case(ACCEPT)
def test_follow_ups_that_changed_since_the_page_opened_stop_everything(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home)
    worker = done_with_follow_ups(h)
    main = inboxes("orch-1")
    app = app_for(home)
    # After the page listed three, the worker records a fourth and the orchestrator dismisses one.
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "新的", "detail": "说明"}])
    h.run("follow_up_dismiss", ORCH, follow_up_ids=["F-T001-2"], reason="已并入别处")
    status, out = app.accept_with("T001", body("acc-0000004", PICKS))
    assert status == 409 and out["code"] == "follow_ups_changed"
    assert [f["follow_up_id"] for f in out["follow_ups"]] == ["F-T001-1", "F-T001-3", "F-T001-4"]
    assert out["handled"] == [
        {"follow_up_id": "F-T001-2", "status": "dismissed", "converted_to": None}
    ]
    assert h.status("T001") == "done" and accepted(h) == []
    assert main.wait(1, timeout=1) == []
    # Checked again, with the list as it now stands: accepted and sent.
    picks = [{"follow_up_id": "F-T001-4", "decision": "defer", "comment": "下个月再看"}]
    seen = ["F-T001-1", "F-T001-3", "F-T001-4"]
    status, out = app.accept_with("T001", body("acc-0000005", picks, seen=seen))
    assert status == 200 and out["message"]["state"] == "sent"
    assert "F-T001-4（新的）暂不处理。备注：下个月再看" in out["words"]


@pytest.mark.use_case(ACCEPT)
@pytest.mark.transition("G-USER")
def test_a_changed_task_is_not_accepted_and_nothing_is_sent(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home)
    done_with_follow_ups(h)
    main = inboxes("orch-1")
    app = app_for(home)
    status, out = app.accept_with("T001", {**body("acc-0000006", PICKS), "revision": 2})
    assert status == 409 and h.status("T001") == "done"
    assert "没有验收" in out["message"] and "words" not in out
    assert main.wait(1, timeout=1) == []


@pytest.mark.use_case(ACCEPT)
def test_words_not_delivered_are_sent_again_on_retry(
    home: Home, inboxes: Callable[[str], FakeInbox], monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(home)
    done_with_follow_ups(h)
    app = app_for(home)
    # The orchestrator is not running: accepted, the words kept for 「重新发送」.
    status, out = app.accept_with("T001", body("acc-0000007", PICKS))
    assert status == 200 and h.status("T001") == "accepted"
    assert out["message"]["state"] == "not_sent" and out["message"]["code"] == "not_running"
    assert out["words"].startswith("T001 已在 Dashboard 中验收")
    main = inboxes("orch-1")
    status, out = app.accept_with("T001", body("acc-0000007", PICKS, resend=True))
    assert status == 200 and out["duplicate"] is True and out["message"]["state"] == "sent"
    assert len(main.wait(1)) == 1 and len(accepted(h)) == 1
    # A write that may or may not have arrived is sent again only when the user asks.
    h.complete("T002")
    h.run("follow_up_record", ORCH, task_id="T002", items=[{"title": "一条", "detail": "说明"}])
    calls: list[str] = []

    def unknown(session: str, text: str, directory: Path | None = None) -> session_inbox.Outcome:
        calls.append(text)
        return session_inbox.Outcome("unknown", "写入中途出错（OSError）")

    monkeypatch.setattr(session_inbox, "deliver", unknown)
    picks = [{"follow_up_id": "F-T002-1", "decision": "convert", "comment": ""}]
    second = {**body("acc-0000008", picks, seen=["F-T002-1"])}
    status, out = app.accept_with("T002", second)
    assert status == 200 and out["message"]["state"] == "unknown" and len(calls) == 1
    assert app.accept_with("T002", second)[1]["message"]["state"] == "unknown"
    assert len(calls) == 1  # a plain retry does not write again
    app.accept_with("T002", {**second, "resend": True})
    assert len(calls) == 2


@pytest.mark.use_case(ACCEPT)
def test_after_a_restart_a_retry_is_refused_and_the_words_can_still_go(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home)
    done_with_follow_ups(h)
    status, _ = app_for(home).accept_with("T001", body("acc-0000009", PICKS))
    assert status == 200 and h.status("T001") == "accepted"
    # A new app run: the retry is not recorded again, and the page is offered the words.
    app = app_for(home)
    status, out = app.accept_with("T001", body("acc-0000009", PICKS))
    assert status == 409 and "没有验收" in out["message"]
    assert (
        out["words"].splitlines()[1]
        == "F-T001-1（第 1 条）转任务。备注：和 F-T001-3 合并成一个任务"
    )
    main = inboxes("orch-1")
    status, out = app.accept_with("T001", body("acc-0000009", PICKS, resend=True))
    assert status == 200 and out["accept"]["accepted_before"] is True
    assert out["message"]["state"] == "sent" and len(accepted(h)) == 1
    [sent] = main.wait(1)
    assert "（revision 1）。follow-up：" in sent["message"]["content"]


@pytest.mark.use_case(ACCEPT)
def test_requests_the_dialog_would_not_send_are_refused(home: Home) -> None:
    h = Harness(home)
    done_with_follow_ups(h)
    app = app_for(home)
    long = [{"follow_up_id": "F-T001-1", "decision": None, "comment": "长" * 301}]
    bad = [
        body("short", PICKS),
        body("acc-0000010", [{"follow_up_id": "F-T001-9", "decision": "convert"}]),
        body("acc-0000011", [{"follow_up_id": "F-T001-1", "decision": "later"}]),
        body("acc-0000012", long),
        body("acc-0000013", [PICKS[0], PICKS[0]]),
        {**body("acc-0000014", PICKS), "revision": "1"},
        body("acc-0000015", PICKS, resend="yes"),
    ]
    for request in bad:
        status, out = app.accept_with("T001", request)
        assert status == 400 and out["ok"] is False, request
    assert h.status("T001") == "done"
    # The words the orchestrator receives stay within what one message carries.
    many = Harness(home)
    many.complete("T002")
    items = [{"title": "标" * 60, "detail": "说明"} for _ in range(20)]
    many.run("follow_up_record", ORCH, task_id="T002", items=items)
    ids = [f"F-T002-{i}" for i in range(1, 21)]
    picks = [{"follow_up_id": i, "decision": "convert", "comment": "注" * 300} for i in ids]
    status, out = app.accept_with("T002", body("acc-0000016", picks, seen=ids))
    assert status == 400 and out["code"] == "too_long" and many.status("T002") == "done"


@pytest.mark.use_case(ACCEPT)
def test_the_orchestrator_is_told_how_to_take_the_picks(home: Home) -> None:
    h = Harness(home)
    words = accept_dialog.tagged("T001", "acc-0000017", "T001 已在 Dashboard 中验收。follow-up：")

    def prompt(text: str) -> Any:
        env = {SESSION_ENV: "orch-1"}
        fields = {"cwd": str(h.home.root), "hook_event_name": "UserPromptSubmit", "prompt": text}
        return Guard(h.home, env, fields).run("UserPromptSubmit")

    told = prompt(words)["hookSpecificOutput"]["additionalContext"]
    assert "Dashboard 验收对话框发来的 follow-up 选择" in told and "acc-0000017" in told
    assert "不要再登记" in told
    # Another session's message carrying the same tag is not the user's.
    assert prompt(f'<cross-session-message from="w">{words}</cross-session-message>') is None


@pytest.mark.use_case(ACCEPT)
def test_the_orchestrators_keys_record_each_pick_once(home: Home) -> None:
    """The tsw-orchestrate skill's keys (dash-<command_id>-<follow-up>): a message that arrives
    again records nothing twice, even a 暂不处理 that leaves the follow-up open (review r1 F1)."""
    h = Harness(home)
    done_with_follow_ups(h)
    h.run("user_accept", task_id="T001", user_source=h.source("T001", 1, "accept"))
    words = "T001 已在 Dashboard 中验收。follow-up：\nF-T001-1（第 1 条）暂不处理"
    source = {
        **h.source("T001", 1, "follow_up", words),
        "message_ref": "dashboard:acc-0000018",
        "via": "dashboard",
    }
    key = "dash-acc-0000018-F-T001-1"
    defer = {"follow_up_id": "F-T001-1", "reason": "用户在 Dashboard 中选择暂不处理"}
    first = h.run(
        "follow_up_update", **defer, recheck_after="2026-12-14", user_source=source, command_id=key
    )
    assert first["duplicate"] is False
    again = h.run(
        "follow_up_update", **defer, recheck_after="2026-12-14", user_source=source, command_id=key
    )
    assert again["duplicate"] is True
    with pytest.raises(TswError) as other:  # the same key with another date: already handled
        h.run(
            "follow_up_update",
            **defer,
            recheck_after="2026-12-15",
            user_source=source,
            command_id=key,
        )
    assert other.value.details["reason"] == "command_conflict"
    dismiss = {"follow_up_ids": ["F-T001-2"], "reason": "用户在 Dashboard 中驳回"}
    h.run(
        "follow_up_dismiss", **dismiss, user_source=source, command_id="dash-acc-0000018-F-T001-2"
    )
    assert (
        h.run(
            "follow_up_dismiss",
            **dismiss,
            user_source=source,
            command_id="dash-acc-0000018-F-T001-2",
        )["duplicate"]
        is True
    )
    kinds = [e.type for e in h.ledger.storage.read(since=0) if e.type.startswith("follow_up.")]
    assert kinds.count("follow_up.updated") == 1 and kinds.count("follow_up.dismissed") == 1
    assert h.query("SELECT recheck_after FROM follow_ups WHERE follow_up_id = 'F-T001-1'") == [
        {"recheck_after": "2026-12-14"}
    ]
