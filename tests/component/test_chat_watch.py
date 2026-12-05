"""A worker's Teams chat watch on the routine board (DN020, T395), through the real tools,
the MCP server the routine session talks to, its hooks and the projection."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from tests.machine_harness import MACHINE, ORCH, Harness
from tools import live
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import inbox as inbox_mod
from tsw.host.identity import SESSION_ENV
from tsw.host.mcp import Server
from tsw.host.status import render
from tsw.hosts.claude_code.hooks import Guard
from tsw.machine import chat_watch
from tsw.machine import routine as routine_mod
from tsw.machine.base import Caller

CHAT = "19:meeting_infinity_thread_v2"
SINCE = "2026-11-05T00:00:00Z"


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def reason_of(call: Any) -> str:
    with pytest.raises(TswError) as exc:
        call()
    return str(exc.value.details.get("reason"))


def teams_id(at: str) -> str:
    return str(int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000))


def msg(at: str, sender: str | None = "colleague", kind: str = "message") -> dict[str, Any]:
    return {
        "id": teams_id(at),
        "createdDateTime": at,
        "messageType": kind,
        "from": {"user": {"id": sender, "displayName": "x"}} if sender else None,
    }


def page(*messages: dict[str, Any]) -> dict[str, Any]:
    data = {"@odata.count": len(messages), "value": list(messages)}
    return {"results": [{"data": data, "statusCode": 200}]}


def start_routine(h: Harness) -> tuple[Caller, Server]:
    out = h.run("routine_start", user_turn=True)
    generation = out["events"][0]["data"]["generation"]
    h.run("routine_bind", generation=generation, session_id="routine-1")
    h.run("routine_detached", generation=generation)
    routine = Caller(role="routine", session_id="routine-1", machine=MACHINE)
    return routine, Server(h.home, {SESSION_ENV: "routine-1"}, h.home.root / "routine")


def working(h: Harness, task_id: str = "T001") -> Caller:
    h.register(task_id)
    h.plan(task_id)
    return h.dispatch(task_id)


def add(h: Harness, worker: Caller, task_id: str = "T001", **extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"task_id": task_id, "chat_id": CHAT, "user_id": "me"}
    return h.run("chat_watch_add", worker, **{**args, **extra})


def fetched(h: Harness, arguments: Any, result: Any) -> None:
    """The routine session fetched with ``arguments``: its PostToolUse hook keeps the result."""
    env = {"CLAUDE_CODE_HOST_SESSION_ID": "routine-1"}
    payload = {
        "cwd": str(h.home.root / "routine"),
        "hook_event_name": "PostToolUse",
        "tool_name": "mcp__workiq__fetch",
        "tool_input": arguments,
        "tool_response": [{"type": "text", "text": json.dumps(result)}],
    }
    Guard(h.home, env, payload).run("PostToolUse")


def watch_rows(server: Server) -> list[dict[str, Any]]:
    return [j for j in server.call("routine_board", {})["jobs"] if j["job_id"] == "chat-watch"]


def forget_checks(h: Harness) -> None:
    """Make every watch due again (as after the interval)."""
    kept = routine_mod.load_cache(h.home)
    kept["watch_checked"] = {}
    (h.home.cache_dir / "routine.json").write_text(json.dumps(kept), encoding="utf-8")


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_worker_adds_and_removes_a_watch_for_its_own_task(home: Home) -> None:
    h = Harness(home)
    routine, _ = start_routine(h)
    worker = working(h)
    out = add(h, worker, label="等 InfinityDB setup 群的回复", ignore_senders=["bot", "me"])
    (event,) = out["events"]
    assert event["type"] == "routine.watch_added" and event["task_id"] == "T001"
    data = event["data"]
    assert data["watch_id"] == "W-T001-1" and data["chat_id"] == CHAT
    assert data["since"] == SINCE and data["every_minutes"] == chat_watch.DEFAULT_EVERY
    assert data["user_id"] == "me" and data["ignore_senders"] == ["bot"]
    assert data["session_ref"] == worker.session_id
    (row,) = h.query("SELECT watch_id, attempt, watermark_at, removed_at FROM chat_watches")
    assert row == {
        "watch_id": "W-T001-1",
        "attempt": "a1",
        "watermark_at": SINCE,
        "removed_at": None,
    }
    # Another task's worker, the routine session and the orchestrator cannot touch it.
    other = working(h, "T002")
    assert reason_of(lambda: add(h, other, task_id="T001")) == "not_bound_worker"
    assert (
        reason_of(lambda: h.run("chat_watch_remove", other, task_id="T001", watch_id="W-T001-1"))
        == "not_bound_worker"
    )
    assert (
        reason_of(lambda: h.run("chat_watch_remove", other, task_id="T002", watch_id="W-T001-1"))
        == "watch_not_found"
    )
    assert reason_of(lambda: add(h, routine)) == "role_denied"
    assert reason_of(lambda: add(h, ORCH)) == "role_denied"
    removed = h.run(
        "chat_watch_remove", worker, task_id="T001", watch_id="W-T001-1", reason="已收到回复"
    )
    assert removed["events"][0]["type"] == "routine.watch_removed"
    assert removed["events"][0]["data"] == {
        "watch_id": "W-T001-1",
        "by": "worker",
        "reason": "已收到回复",
    }
    assert (
        reason_of(lambda: h.run("chat_watch_remove", worker, task_id="T001", watch_id="W-T001-1"))
        == "watch_inactive"
    )
    with h.ledger.view() as conn:
        assert chat_watch.active_watches(conn) == []


@pytest.mark.use_case("UC-ROUTINE-003")
def test_adding_is_refused_with_a_reason(home: Home) -> None:
    h = Harness(home, {"routine": {"interval_minutes": 10}})
    start_routine(h)
    worker = working(h)
    assert reason_of(lambda: add(h, worker, every_minutes=5)) == "invalid_interval"
    assert reason_of(lambda: add(h, worker, every_minutes=1441)) == "invalid_interval"
    assert reason_of(lambda: add(h, worker, user_id=None)) == "user_id_required"
    assert reason_of(lambda: add(h, worker, since="yesterday")) == "invalid_input"
    assert reason_of(lambda: add(h, worker, since="2026-11-04T12:00:00")) == "invalid_input"
    first = add(h, worker, every_minutes=10, since="2026-11-04T12:00:00+08:00")
    assert first["events"][0]["data"]["since"] == "2026-11-04T04:00:00Z"
    # A since within a second keeps its milliseconds, like the watermark (PR review).
    precise = add(h, worker, chat_id="19:p_thread_v2", since="2026-11-04T06:00:00.900Z")
    assert precise["events"][0]["data"]["since"] == "2026-11-04T06:00:00.900Z"
    h.run("chat_watch_remove", worker, task_id="T001", watch_id="W-T001-2")
    assert reason_of(lambda: add(h, worker)) == "watch_exists"
    add(h, worker, chat_id="19:b_thread_v2")
    add(h, worker, chat_id="19:c_thread_v2")
    assert reason_of(lambda: add(h, worker, chat_id="19:d_thread_v2")) == "watch_limit"
    # Taking one down makes room again.
    h.run("chat_watch_remove", worker, task_id="T001", watch_id="W-T001-3")
    assert add(h, worker, chat_id="19:d_thread_v2")["events"][0]["data"]["watch_id"] == "W-T001-5"


@pytest.mark.use_case("UC-ROUTINE-003")
def test_the_users_teams_id_comes_from_a_card_when_not_given(home: Home) -> None:
    h = Harness(home, {"plugins": {"human_channels": ["in-session", "teams-chat"]}})
    start_routine(h)
    worker = working(h)
    asked = h.run("ask_user", worker, task_id="T001", question="A 还是 B？")
    request_id = asked["events"][0]["data"]["request_id"]
    h.clock.now = "2026-11-05T00:30:00Z"  # past the in-session timeout
    h.run("input_handoff", worker, task_id="T001", request_id=request_id)
    h.run("input_relay", task_id="T001", request_id=request_id, channel="teams-chat")
    h.run(
        "channel_sent",
        task_id="T001",
        request_id=request_id,
        chat_id="48:notes",
        message_id=teams_id("2026-11-05T00:00:01Z"),
        sender_id="u-self",
    )
    out = add(h, worker, user_id=None)
    assert out["events"][0]["data"]["user_id"] == "u-self"


@pytest.mark.use_case("UC-ROUTINE-003")
def test_switched_off_routine_or_an_ended_task_refuses_a_watch(home: Home) -> None:
    h = Harness(home, {"routine": {"enabled": False}})
    worker = working(h)
    assert reason_of(lambda: add(h, worker)) == "routine_disabled"


@pytest.mark.use_case("UC-ROUTINE-003")
def test_news_reaches_the_worker_once_and_quiet_runs_wake_no_one(home: Home) -> None:
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker, label="等回复")
    (row,) = watch_rows(server)
    assert row["run"] == {"job_id": "chat-watch", "watch_id": "W-T001-1"}
    assert row["fetch"]["tool"] == "mcp__workiq__fetch" and row["fetch"]["since"] == SINCE
    arguments = row["fetch"]["arguments"]
    assert "$select=id,createdDateTime,from,messageType" in arguments["entityUrls"][0]
    # Due once per interval: listed now, not again in this interval.
    assert watch_rows(server) == []
    # Only the user's own message and a system event: nothing to tell, no event.
    quiet = page(
        msg("2026-11-05T01:00:00.000Z", sender="me"),
        msg("2026-11-05T00:30:00.000Z", kind="systemEventMessage", sender=None),
    )
    fetched(h, arguments, quiet)
    out = server.call("routine_run", row["run"])
    assert out["events"] == [] and out["forward"] == {"send": False} and "next" not in out
    # A colleague replied: one notice to the worker, the orchestrator as fallback.
    forget_checks(h)
    (row,) = watch_rows(server)
    news = page(
        msg("2026-11-05T02:00:00.000Z", sender="alice"),
        msg("2026-11-05T01:30:00.000Z", sender="bob"),
        msg("2026-11-05T01:00:00.000Z", sender="me"),
    )
    fetched(h, arguments, news)
    out = server.call("routine_run", row["run"])
    (event,) = out["events"]
    assert event["type"] == "routine.watch_notified" and event["task_id"] == "T001"
    assert event["data"]["count"] == 2 and event["data"]["senders"] == ["alice", "bob"]
    assert event["data"]["latest_id"] == teams_id("2026-11-05T02:00:00.000Z")
    assert event["data"]["to"] == "worker" and event["data"]["session_id"] == worker.session_id
    forward = out["forward"]
    assert forward["send"] is True and forward["session_id"] == worker.session_id
    assert forward["message"].startswith(
        "[TaskSteward chat-watch] T001 的监视项 W-T001-1（等回复）"
    )
    assert "有 2 条他人的新消息" in forward["message"]
    assert forward["fallback"]["session_id"] == ORCH.session_id
    assert "发送失败" in forward["fallback"]["message"] and forward["fallback"]["do"]
    (watched,) = h.query("SELECT watermark_at, notices FROM chat_watches")
    assert watched == {"watermark_at": "2026-11-05T02:00:00.000Z", "notices": 1}
    # The same messages next time: no second notice.
    forget_checks(h)
    (row,) = watch_rows(server)
    assert row["fetch"]["since"] == "2026-11-05T02:00:00.000Z"
    fetched(h, arguments, news)
    again = server.call("routine_run", row["run"])
    assert again["events"] == [] and again["forward"] == {"send": False}
    # The STATUS card lists the watch.
    with h.ledger.view() as conn:
        page_html = render(conn)
    assert "chat 监视" in page_html and "W-T001-1" in page_html and "最近通知" in page_html


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_caller_cannot_hand_the_script_its_own_news(home: Home) -> None:
    """Only tsw's own read of the kept page reaches the script (PR review): a ``_watch`` in the
    request is dropped, so it neither records a notice nor moves the watermark."""
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    (row,) = watch_rows(server)
    forged = {"found": [{"id": teams_id("2030-01-01T00:00:00Z"), "at": "2030-01-01T00:00:00Z"}]}
    out = server.call("routine_run", {**row["run"], "_watch": forged})
    assert out["events"] == [] and out["forward"] == {"send": False}
    assert h.query("SELECT watermark_at, notices FROM chat_watches") == [
        {"watermark_at": SINCE, "notices": 0}
    ]


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_retried_step_gives_back_its_first_result(home: Home) -> None:
    """A step without ledger events (a page with more to read, a failed read) retried with the
    same command_id takes no page and counts no failure again (PR review)."""
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    (row,) = watch_rows(server)
    top = chat_watch.WATCH_READ_TOP
    newest = [msg(f"2026-11-05T05:{59 - i:02d}:00.000Z") for i in range(top)]
    fetched(h, row["fetch"]["arguments"], page(*newest))
    run = {**row["run"], "command_id": "c-1"}
    first = server.call("routine_run", run)
    again = server.call("routine_run", run)
    assert again["next"] == first["next"] and again["events"] == []
    assert routine_mod.load_cache(h.home)["watch_steps"]["W-T001-1"]["pages"] == 1
    assert (
        reason_of(lambda: server.call("routine_run", {**run, "fetched": "x"})) == "command_conflict"
    )
    # The next page reads on; then failures retried are counted once each.
    step = first["next"]
    fetched(h, step["arguments"], page(msg("2026-11-05T05:00:00.000Z"), msg(SINCE)))
    done = server.call("routine_run", {**step["run"], "command_id": "c-2"})
    assert done["events"][0]["data"]["count"] == top + 1
    forwards: list[dict[str, Any]] = []
    for n in range(routine_mod.TEAMS_FETCH_ALERT_AFTER):
        forget_checks(h)
        (row,) = watch_rows(server)
        failed = {**row["run"], "fetched": "Error: HTTP 429", "command_id": f"f-{n}"}
        forwards.append(server.call("routine_run", failed)["forward"])
        assert server.call("routine_run", failed)["forward"] == forwards[-1]
    (failing,) = routine_mod.failing_fetches(routine_mod.load_cache(h.home))
    assert failing["count"] == routine_mod.TEAMS_FETCH_ALERT_AFTER
    assert forwards[-1]["send"] is True  # the one alert, given back again on its retry


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_long_backlog_is_read_page_by_page(home: Home) -> None:
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    (row,) = watch_rows(server)
    top = chat_watch.WATCH_READ_TOP
    newest = [msg(f"2026-11-05T05:{59 - i:02d}:00.000Z") for i in range(top)]
    fetched(h, row["fetch"]["arguments"], page(*newest))
    first = server.call("routine_run", row["run"])
    assert first["events"] == [] and first["forward"] == {"send": False}
    step = first["next"]
    assert step["run"] == row["run"] and step["tool"] == "mcp__workiq__fetch"
    assert step["arguments"]["entityUrls"][0].endswith("lt+2026-11-05T05:40:00.000Z")
    fetched(h, step["arguments"], page(msg("2026-11-05T05:00:00.000Z"), msg(SINCE)))
    second = server.call("routine_run", step["run"])
    assert "next" not in second
    assert second["events"][0]["data"]["count"] == top + 1


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_watch_ends_with_its_task_or_attempt(home: Home) -> None:
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    h.run(
        "task_cancel",
        task_id="T001",
        worker_stopped=True,
        user_source=h.source("T001", 1, "cancel", "不做了"),
    )
    assert watch_rows(server) == []
    with h.ledger.view() as conn:
        (w,) = [dict(r) for r in conn.execute("SELECT * FROM chat_watches")]
        assert chat_watch.inactive_reason(conn, w) == "task_ended"
    # Accepted by the user the same way; a watch kept through the technical acceptance (done)
    # runs until then.
    second = working(h, "T002")
    add(h, second, task_id="T002")
    h.finalize(second, "T002")
    h.submit(second, "T002")
    h.accept("T002")
    assert h.status("T002") == "done"
    forget_checks(h)
    assert [w["input"]["task_id"] for w in watch_rows(server)] == ["T002"]
    h.run("user_accept", task_id="T002", user_source=h.source("T002", 1, "accept"))
    forget_checks(h)
    assert watch_rows(server) == []
    # The attempt that added it is replaced: the task goes on, the watch does not.
    third = working(h, "T003")
    add(h, third, task_id="T003")
    h.run(
        "task_pause",
        third,
        task_id="T003",
        worker_stopped=True,
        category="external",
        owner="user",
        next_action="等外部回复",
        resume_condition="回复到了",
    )
    forget_checks(h)
    assert [w["input"]["task_id"] for w in watch_rows(server)] == ["T003"]
    h.run("attempt_update", task_id="T003", attempt="a1", event="replaced", evidence="换会话")
    forget_checks(h)
    assert watch_rows(server) == []
    with h.ledger.view() as conn:
        (w,) = [dict(r) for r in conn.execute("SELECT * FROM chat_watches WHERE task_id = 'T003'")]
        assert chat_watch.inactive_reason(conn, w) == "attempt_ended"


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_stopped_worker_is_told_through_the_orchestrator(home: Home) -> None:
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    (row,) = watch_rows(server)
    h.run(
        "task_pause",
        worker,
        task_id="T001",
        worker_stopped=True,
        category="external",
        owner="user",
        next_action="等外部回复",
        resume_condition="回复到了",
    )
    fetched(h, row["fetch"]["arguments"], page(msg("2026-11-05T03:00:00.000Z")))
    out = server.call("routine_run", row["run"])
    (event,) = out["events"]
    assert event["data"]["to"] == "orchestrator" and event["data"]["phase"] == "stopped"
    forward = out["forward"]
    assert forward["session_id"] == ORCH.session_id and "fallback" not in forward
    assert "不能接收（阶段 stopped）" in forward["message"]
    # With no orchestrator either, nothing is recorded and the watermark stays: the news is
    # found again on a later run, once someone can be told (PR review).
    h.ledger.commit(lease.release("orch-1", machine=MACHINE, actor={"role": "orchestrator"}))
    forget_checks(h)
    (row,) = watch_rows(server)
    fetched(h, row["fetch"]["arguments"], page(msg("2026-11-05T04:00:00.000Z")))
    quiet = server.call("routine_run", row["run"])
    assert quiet["events"] == [] and quiet["forward"] == {"send": False}
    assert h.query("SELECT watermark_at, notices FROM chat_watches") == [
        {"watermark_at": "2026-11-05T03:00:00.000Z", "notices": 1}
    ]


@pytest.mark.use_case("UC-ROUTINE-003")
def test_a_watched_chat_that_cannot_be_read_is_reported_once(home: Home) -> None:
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h)
    add(h, worker)
    after = routine_mod.TEAMS_FETCH_ALERT_AFTER
    forwards = []
    for _ in range(after + 1):
        forget_checks(h)
        (row,) = watch_rows(server)
        forwards.append(
            server.call("routine_run", {**row["run"], "fetched": "Error: HTTP 429"})["forward"]
        )
    assert [f["send"] for f in forwards] == [False] * (after - 1) + [True, False]
    alert = forwards[after - 1]
    assert alert["session_id"] == worker.session_id and "HTTP 429" in alert["message"]
    assert alert["fallback"]["session_id"] == ORCH.session_id
    cache = routine_mod.load_cache(h.home)
    with h.ledger.view() as conn:
        found = inbox_mod.attention(conn, h.ledger.storage, h.config, cache, h.clock.now)
    failing = [a for a in found["routine"] if a["state"] == "fetch_failing"]
    assert failing[0]["watch_id"] == "W-T001-1" and failing[0]["count"] == after + 1
    # Nothing in the ledger: no notice was recorded for a failed read.
    assert h.query("SELECT notices FROM chat_watches") == [{"notices": 0}]


@pytest.mark.use_case("UC-ROUTINE-003")
def test_routine_e2e_chat_watch_check_reads_the_real_events(home: Home) -> None:
    """Check CW of routine-e2e (T395) accepts the events the real tools write, and fails when the
    worker never took the watch down."""
    h = Harness(home)
    _, server = start_routine(h)
    worker = working(h, "T003")
    add(h, worker, task_id="T003", chat_id="48:notes", user_id="live-nobody")
    (row,) = watch_rows(server)
    fetched(h, row["fetch"]["arguments"], page(msg("2026-11-05T03:00:00.000Z", sender="me")))
    assert server.call("routine_run", row["run"])["forward"]["session_id"] == worker.session_id

    def evs() -> list[dict[str, Any]]:
        return [
            {
                "sequence": e.sequence,
                "type": e.type,
                "task_id": e.task_id,
                "attempt": e.attempt,
                "actor": e.actor,
                "data": e.data,
                "time": e.time,
            }
            for e in h.ledger.storage.read(since=0)
        ]

    early = live.chat_watch_round(evs())
    assert early["status"] == "failed"
    assert "worker 没有撤下监视项" in early["evidence"]["problems"]
    h.run("progress_note", worker, task_id="T003", text="chat-watch 通知：1 条，已读取")
    h.run("chat_watch_remove", worker, task_id="T003", watch_id="W-T003-1")
    result = live.chat_watch_round(evs())
    assert result["status"] == "passed", result
