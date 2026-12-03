"""A worker's chat watch, its deterministic pieces (DN006 §8.9.5a): when a watch is due, how a
listed page is read against the watermark, and what the worker is told."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from tsw.machine import chat_watch
from tsw.machine.routine import TEAMS_FETCH_ALERT_AFTER, failing_fetches, note_watch_fetch

CHAT = "19:meeting_abc_thread_v2"


def teams_id(at: str) -> str:
    return str(int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000))


def msg(at: str, sender: str | None = "colleague", kind: str = "message") -> dict[str, Any]:
    out: dict[str, Any] = {"id": teams_id(at), "createdDateTime": at, "messageType": kind}
    out["from"] = {"user": {"id": sender}} if sender else None
    return out


def page(*messages: dict[str, Any]) -> dict[str, Any]:
    data = {"@odata.count": len(messages), "value": list(messages)}
    return {"results": [{"data": data, "statusCode": 200}]}


def row(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "watch_id": "W-T001-1",
        "task_id": "T001",
        "attempt": "a1",
        "chat_id": CHAT,
        "label": "等回复",
        "user_id": "me",
        "ignore_senders": json.dumps(["bot"]),
        "every_minutes": 60,
        "watermark_at": "2026-12-02T04:39:00Z",
    }
    return {**base, **over}


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_watch_is_due_by_its_own_interval() -> None:
    w = row()
    assert chat_watch.due(w, None, "2026-12-02T05:00:00Z", 10)  # never looked at
    assert chat_watch.due(w, "garbled", "2026-12-02T05:00:00Z", 10)  # a damaged record
    # Half a routine interval of slack: a timer firing early does not put it off an interval.
    assert chat_watch.due(w, "2026-12-02T05:00:00Z", "2026-12-02T05:55:00Z", 10)
    assert not chat_watch.due(w, "2026-12-02T05:00:00Z", "2026-12-02T05:54:59Z", 10)
    assert chat_watch.due(row(every_minutes=10), "2026-12-02T05:00:00Z", "2026-12-02T05:05:00Z", 10)


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_page_lists_ids_times_and_senders_only() -> None:
    first = chat_watch.first_step(CHAT)
    (path,) = first["arguments"]["entityUrls"]
    assert path == (
        f"/me/chats/{CHAT}/messages?$top={chat_watch.WATCH_READ_TOP}"
        "&$orderby=createdDateTime+desc&$select=id,createdDateTime,from,messageType"
    )
    assert "body" not in path


@pytest.mark.use_case("UC-ROUTINE-003")
def test_new_messages_are_others_after_the_watermark() -> None:
    w = row()
    fetched = page(
        msg("2026-12-02T06:00:00.000Z"),  # new
        msg("2026-12-02T05:30:00.000Z", sender="me"),  # the user's own
        msg("2026-12-02T05:20:00.000Z", sender="bot"),  # ignored by the worker
        msg("2026-12-02T05:10:00.000Z", kind="systemEventMessage", sender=None),  # someone added
        msg("2026-12-02T05:00:00.000Z", sender="other"),  # new
        msg("2026-12-02T04:39:00.000Z"),  # at the watermark: seen
        msg("2026-12-02T04:00:00.000Z"),  # before it
    )
    out = chat_watch.progress(w, chat_watch.first_step(CHAT), fetched)
    assert out["failure"] is None and out["next"] is None and out["at_least"] is False
    assert [m["id"] for m in out["found"]] == [
        teams_id("2026-12-02T06:00:00.000Z"),
        teams_id("2026-12-02T05:00:00.000Z"),
    ]
    assert out["found"][1]["sender"] == "other"
    # Nothing newer than the watermark: nothing found.
    quiet = chat_watch.progress(row(watermark_at="2026-12-02T06:00:00Z"), first_step(), fetched)
    assert quiet["found"] == [] and quiet["next"] is None


@pytest.mark.use_case("UC-ROUTINE-003")
def test_the_watermark_keeps_milliseconds() -> None:
    # The newest message notified was created at .500 within its second: as the new watermark it
    # must not count again, and one created later in the same second must.
    at = "2026-12-02T06:00:00.500Z"
    found = chat_watch.progress(row(), first_step(), page(msg(at)))["found"]
    assert found[0]["at"] == at
    later = page(msg("2026-12-02T06:00:00.900Z"), msg(at))
    again = chat_watch.progress(row(watermark_at=at), first_step(), later)
    assert [m["at"] for m in again["found"]] == ["2026-12-02T06:00:00.900Z"]


def first_step() -> dict[str, Any]:
    return chat_watch.first_step(CHAT)


@pytest.mark.use_case("UC-ROUTINE-003")
def test_full_pages_go_on_until_the_watermark_or_the_page_limit() -> None:
    top = chat_watch.WATCH_READ_TOP
    w = row(watermark_at="2026-12-01T00:00:00Z")
    newest = [msg(f"2026-12-02T05:{59 - i:02d}:00.000Z") for i in range(top)]
    out = chat_watch.progress(w, first_step(), page(*newest))
    assert out["failure"] is None and len(out["found"]) == top
    step = out["next"]
    assert step["pages"] == 1 and len(step["found"]) == top
    assert step["arguments"]["entityUrls"][0].endswith(
        "&$filter=createdDateTime+lt+2026-12-02T05:40:00.000Z"
    )
    # The page reaching the watermark ends the read; what was found before is kept.
    older = page(msg("2026-12-02T05:00:00.000Z"), msg("2026-11-30T00:00:00.000Z"))
    done = chat_watch.progress(w, step, older)
    assert done["next"] is None and len(done["found"]) == top + 1 and not done["at_least"]
    # At the page limit, a read not yet at the watermark stops and says "at least".
    last = {**step, "pages": chat_watch.WATCH_MAX_PAGES - 1}
    capped = chat_watch.progress(w, last, page(*newest))
    assert capped["next"] is None and capped["at_least"] is True


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_page_that_does_not_hold_together_fails() -> None:
    w = row()
    assert chat_watch.progress(w, first_step(), "Error: HTTP 429")["failure"]
    # A Teams message ID is its creation time in milliseconds: one that is not does not hold.
    bad = page({"id": teams_id("2026-12-02T07:00:00Z"), "createdDateTime": "2026-12-02T06:00:00Z"})
    assert "不一致" in chat_watch.progress(w, first_step(), bad)["failure"]
    counted = {"results": [{"data": {"@odata.count": 3, "value": []}, "statusCode": 200}]}
    assert "条数" in chat_watch.progress(w, first_step(), counted)["failure"]


@pytest.mark.use_case("UC-ROUTINE-003")
def test_failures_are_counted_per_watch() -> None:
    kept: dict[str, Any] = {}
    w = row()
    alerts = [
        note_watch_fetch(kept, w, "HTTP 429", "2026-12-02T05:00:00Z", done=False)
        for _ in range(TEAMS_FETCH_ALERT_AFTER + 1)
    ]
    assert [a is not None for a in alerts] == [False] * (TEAMS_FETCH_ALERT_AFTER - 1) + [
        True,
        False,
    ]
    (failing,) = failing_fetches(kept)
    assert failing["job_id"] == "chat-watch" and failing["watch_id"] == "W-T001-1"
    assert failing["chat_id"] == CHAT and failing["count"] == TEAMS_FETCH_ALERT_AFTER + 1
    # A step with more to read leaves the count; a read through ends it.
    note_watch_fetch(kept, w, None, "2026-12-02T06:00:00Z", done=False)
    assert failing_fetches(kept)
    note_watch_fetch(kept, w, None, "2026-12-02T06:00:00Z", done=True)
    assert failing_fetches(kept) == []


@pytest.mark.use_case("UC-ROUTINE-003")
def test_the_notice_names_the_chat_count_time_and_link() -> None:
    data = {
        "watch_id": "W-T001-1",
        "chat_id": CHAT,
        "count": 2,
        "latest_id": "1764654000000",
        "latest_at": "2026-12-02T06:00:00Z",
        "senders": ["a", "b"],
        "to": "worker",
        "session_id": "w-1",
    }
    text = chat_watch.notice_text(row(), data)
    assert text.startswith("[TaskSteward chat-watch] T001 的监视项 W-T001-1（等回复）")
    assert f"Teams chat {CHAT} 有 2 条他人的新消息（最新 2026-12-02T06:00:00Z，2 位发送者）" in text
    assert "https://teams.microsoft.com/l/message/19%3Ameeting_abc_thread_v2/1764654000000" in text
    assert "chat_watch_remove" in text and "不是用户的话" in text
    capped = chat_watch.notice_text(row(), {**data, "at_least": True})
    assert "至少 2 条" in capped
    stopped = chat_watch.notice_text(row(), {**data, "to": "orchestrator", "phase": "stopped"})
    assert "不能接收（阶段 stopped）" in stopped and "转给主会话" in stopped
    fallback = chat_watch.fallback_text(row(), data)
    assert "发送失败" in fallback and "w-1" in fallback and "chat_watch_remove" in fallback
