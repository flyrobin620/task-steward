# Tool inputs and fetched host data are untyped JSON walked field by field.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""A worker's Teams chat watch on the routine board (DN020, T395).

A worker waiting for replies in a Teams chat (a question put to colleagues outside TaskSteward)
adds a watch for its task (``chat_watch_add``). The routine session lists the chat every so often
(message IDs, times, senders and types only, never the bodies) and, once someone other than the
user wrote something after the watermark, tells that worker session so it reads the chat itself
and decides whether to keep the watch or take it down (``chat_watch_remove``). The routine session
decides nothing; nothing goes through the orchestrator unless the worker cannot be reached.

A watch ends by itself once its task is accepted, cancelled or archived, or its attempt is no
longer the task's current one or has ended: derived from the ledger, like the tasks of the
``teams-replies`` row, with no event of its own.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from tsw.commands import Command, CommitContext
from tsw.errors import rejected
from tsw.events import EventDraft
from tsw.lease import format_time, parse_time
from tsw.machine import routine as routine_mod  # the Teams reading helpers (cyclic, by name)
from tsw.machine.base import ToolEnv, items, opt_text, strings, text, tool, worker_attempt
from tsw.machine.model import current_attempt, next_item_id, row_dict, task
from tsw.plugins.words import w

CHAT_WATCH = "chat-watch"
WATCHES_PER_TASK = 3  # active watches a task may hold (DN020)
DEFAULT_EVERY = 60  # minutes between two looks at a chat
MAX_EVERY = 1440
# One page of a chat listed without bodies: small enough for one host tool result.
WATCH_READ_TOP = 20
# Pages read in one look: past them the count is "at least" (a busy chat, a long absence).
WATCH_MAX_PAGES = 5
WATCH_LIST_FIELDS = "id,createdDateTime,from,messageType"
ENDED = ("accepted", "cancelled", "archived")
ENDED_PHASES = ("replaced", "closed")
# Where the worker can take a message: its session exists and is bound.
REACHABLE_PHASES = ("live", "standby")


# What a routine session does when the message to the worker could not be sent: carried by the
# forward itself, so a routine session started before ``fallback`` existed does it too.
def fallback_do() -> str:
    """The step, in the host's words."""
    return (
        f"发给 session_id 失败（工具报错、会话不存在或被拒）时，用 {w('send_message')} "
        "把 fallback.message 原样发给 fallback.session_id；不作判断"
    )


def watch_time(value: str) -> datetime:
    """A watch's time: tsw's own (whole seconds) or a message's (milliseconds, the precision of
    a Teams message ID). The watermark keeps the milliseconds, or a message created within the
    second of the newest one notified would count again."""
    at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _cmd(env: ToolEnv, op: str, inp: Mapping[str, Any], build: Any) -> Command:
    return Command(
        actor=env.caller.actor(),
        input={"op": op, **inp},
        build=build,
        command_id=opt_text(inp, "command_id"),
    )


# ---------------------------------------------------------------------- the ledger's watches


def watch(conn: sqlite3.Connection, watch_id: str) -> dict[str, Any] | None:
    return row_dict(
        conn.execute("SELECT * FROM chat_watches WHERE watch_id = ?", (watch_id,)).fetchone()
    )


def inactive_reason(conn: sqlite3.Connection, row: Mapping[str, Any]) -> str | None:
    """Why a watch no longer runs, or None while it does (DN020 “有效与失效”)."""
    if row["removed_at"]:
        return "removed"
    found = row_dict(
        conn.execute("SELECT status FROM tasks WHERE task_id = ?", (row["task_id"],)).fetchone()
    )
    if found is None or str(found["status"]) in ENDED:
        return "task_ended"
    current = current_attempt(conn, str(row["task_id"]))
    if current is None or str(current["attempt"]) != str(row["attempt"]):
        return "attempt_replaced"
    if str(current["phase"]) in ENDED_PHASES:
        return "attempt_ended"
    return None


def active_watches(conn: sqlite3.Connection, task_id: str | None = None) -> list[dict[str, Any]]:
    """The watches that still run, oldest first; only the task's when ``task_id`` is given."""
    query = "SELECT * FROM chat_watches WHERE removed_at IS NULL"
    params: tuple[Any, ...] = ()
    if task_id is not None:
        query += " AND task_id = ?"
        params = (task_id,)
    rows = [dict(r) for r in conn.execute(query + " ORDER BY added_seq", params)]
    return [r for r in rows if inactive_reason(conn, r) is None]


def ignored(row: Mapping[str, Any]) -> set[str]:
    """The senders whose messages do not count: the user and the ones the worker named."""
    others = json.loads(str(row["ignore_senders"] or "[]"))
    return {str(row["user_id"]), *(str(s) for s in others if s)}


def user_teams_id(conn: sqlite3.Connection) -> str | None:
    """The user's own Teams ID as the latest Teams card recorded it (DN014 §3), if any."""
    found = conn.execute(
        "SELECT sender_id FROM channel_messages WHERE channel = ? AND sender_id IS NOT NULL "
        "ORDER BY sent_at DESC LIMIT 1",
        (routine_mod.TEAMS_CHANNEL,),
    ).fetchone()
    return str(found["sender_id"]) if found else None


# ---------------------------------------------------------------------- tools


@tool(
    "chat_watch_add",
    "worker",
    description=(
        "在例行表中为本任务挂一个 Teams chat 监视项（DN020）：例行会话按间隔列出这个 "
        "chat 的消息 ID、时间与发送者（不读正文），有他人的新消息时通知本 worker 会话自己去读。"
        "在 chat 中等别人回复、回复到了才能继续时用；不要再自己设定时提醒"
    ),
)
def chat_watch_add(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    chat_id = text(inp, "chat_id").strip()
    since_text = opt_text(inp, "since")
    user_text = opt_text(inp, "user_id")
    label = (opt_text(inp, "label") or "").strip()
    if "\n" in label:
        raise rejected("label 只写一行", reason="invalid_input", field="label")
    others = strings(items(inp, "ignore_senders", required=False), "ignore_senders")
    every = inp.get("every_minutes", DEFAULT_EVERY)
    if isinstance(every, bool) or not isinstance(every, int):
        raise rejected(
            "every_minutes 应为整数（分钟）", reason="invalid_input", field="every_minutes"
        )
    since: str | None = None
    if since_text is not None:
        try:
            at = datetime.fromisoformat(since_text.strip().replace("Z", "+00:00"))
            if at.tzinfo is None:
                raise ValueError("no time zone")
            # A since within a second keeps its milliseconds, the precision of the watermark.
            since = routine_mod.ms_time(at) if at.microsecond else format_time(at)
        except ValueError as exc:
            raise rejected(
                "since 不是可读的时间（ISO 8601）", reason="invalid_input", field="since"
            ) from exc

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if str(row["status"]) in ENDED:
            raise rejected("任务已结束", reason="task_closed", status=row["status"])
        attempt = worker_attempt(ctx.conn, env, task_id)
        if not env.config.get("routine.enabled"):
            raise rejected(
                "配置关闭了例行会话（routine.enabled）：监视项不会运行", reason="routine_disabled"
            )
        floor = int(env.config.get("routine.interval_minutes"))
        if every < floor or every > MAX_EVERY:
            raise rejected(
                f"检查间隔须在 {floor}（例行会话的运行间隔）到 {MAX_EVERY} 分钟之间",
                reason="invalid_interval",
                minimum=floor,
                maximum=MAX_EVERY,
            )
        mine = active_watches(ctx.conn, task_id)
        same = next((w for w in mine if w["chat_id"] == chat_id), None)
        if same is not None:
            raise rejected(
                "本任务已在监视这个 chat：要改参数先撤下再加",
                reason="watch_exists",
                watch_id=same["watch_id"],
            )
        if len(mine) >= WATCHES_PER_TASK:
            raise rejected(
                f"本任务的监视项已达上限（{WATCHES_PER_TASK} 个）：先撤下不再需要的",
                reason="watch_limit",
                watches=[w["watch_id"] for w in mine],
            )
        user_id = (user_text or "").strip() or user_teams_id(ctx.conn)
        if not user_id:
            raise rejected(
                "不知道用户本人的 Teams ID：用 user_id 给出（例如 WorkIQ fetch /me?$select=id）",
                reason="user_id_required",
            )
        watch_id = next_item_id(ctx.conn, "chat_watches", "watch_id", "W", task_id)
        start = since or ctx.now
        return [
            EventDraft(
                type="routine.watch_added",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=str(attempt["attempt"]),
                data={
                    "watch_id": watch_id,
                    "job_id": CHAT_WATCH,
                    "chat_id": chat_id,
                    "since": start,
                    "user_id": user_id,
                    "ignore_senders": sorted(set(others) - {user_id}),
                    "every_minutes": every,
                    "label": label,
                    "session_ref": attempt["session_ref"],
                },
            )
        ]

    return _cmd(env, "chat_watch_add", inp, build)


@tool(
    "chat_watch_remove",
    "worker",
    description="撤下本任务的 Teams chat 监视项（DN020）：回复已经读到、不再需要等时",
)
def chat_watch_remove(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    watch_id = text(inp, "watch_id").strip()
    reason = (opt_text(inp, "reason") or "").strip()

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        attempt = worker_attempt(ctx.conn, env, task_id)
        found = watch(ctx.conn, watch_id)
        if found is None or found["task_id"] != task_id:
            raise rejected("本任务没有这个监视项", reason="watch_not_found", watch_id=watch_id)
        why = inactive_reason(ctx.conn, found)
        if why is not None:
            raise rejected("监视项已失效或已撤下", reason="watch_inactive", why=why)
        data: dict[str, Any] = {"watch_id": watch_id, "by": "worker"}
        if reason:
            data["reason"] = reason
        return [
            EventDraft(
                type="routine.watch_removed",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=str(attempt["attempt"]),
                data=data,
            )
        ]

    return _cmd(env, "chat_watch_remove", inp, build)


# ---------------------------------------------------------------------- the routine board


def due(row: Mapping[str, Any], checked: Any, now: str, interval_minutes: int) -> bool:
    """Whether a watch is looked at in this run: never listed before (or the record is lost), or
    ``every_minutes`` less half a routine interval since it was last listed, so timers firing a
    few seconds early do not put it off by a whole interval."""
    if not isinstance(checked, str):
        return True
    try:
        last = parse_time(checked)
    except ValueError:
        return True
    slack = timedelta(minutes=interval_minutes) / 2
    return parse_time(now) - last >= timedelta(minutes=int(row["every_minutes"])) - slack


def list_path(chat_id: str, before: str | None = None) -> str:
    """A page of the chat: IDs, creation times, senders and types, newest first, no bodies."""
    path = (
        f"/me/chats/{chat_id}/messages?$top={WATCH_READ_TOP}"
        f"&$orderby=createdDateTime+desc&$select={WATCH_LIST_FIELDS}"
    )
    return f"{path}&$filter=createdDateTime+lt+{before}" if before else path


def first_step(chat_id: str) -> dict[str, Any]:
    return {"arguments": {"entityUrls": [list_path(chat_id)]}, "pages": 0, "found": []}


def read_path(chat_id: str) -> str:
    """How the worker reads the chat itself (with the bodies), for the notice."""
    return f"/me/chats/{chat_id}/messages?$top=20&$orderby=createdDateTime+desc"


def message_link(chat_id: str, message_id: str) -> str:
    """The Teams link of a message in a chat."""
    context = quote('{"contextType":"chat"}', safe="")
    return (
        f"https://teams.microsoft.com/l/message/{quote(chat_id, safe='')}/"
        f"{quote(message_id, safe='')}?context={context}"
    )


def _kind(message: Mapping[str, Any]) -> str:
    value = message.get("messageType")
    return str(value) if isinstance(value, str) and value else "message"


def progress(row: Mapping[str, Any], step: Mapping[str, Any], fetched: Any) -> dict[str, Any]:
    """One page of a watch (DN020 “读取”): checked as ``teams-replies`` checks a listed
    page, the messages on it newer than the watermark from senders not ignored, and the page
    after it. Returns ``failure``, ``next`` (the next step, or None once read through) and
    ``found`` (the new messages so far: ID, creation time, sender) and ``at_least`` (stopped at
    ``WATCH_MAX_PAGES`` before reaching the watermark)."""
    failure = routine_mod.fetch_failure(fetched)
    messages = [] if failure is not None else routine_mod.fetched_messages(fetched)
    if failure is None:
        failure = routine_mod.listing_problem(fetched, messages)
    if failure is not None:
        return {"failure": failure, "next": None, "found": [], "at_least": False}
    floor = watch_time(str(row["watermark_at"]))
    skip = ignored(row)
    found: list[dict[str, Any]] = [
        dict(m) for m in step.get("found") or [] if isinstance(m, Mapping)
    ]
    known = {str(m.get("id")) for m in found}
    times: list[datetime] = []
    for message in messages:
        message_id = str(message.get("id") or "")
        created = routine_mod.created_at(message)
        if created is not None:
            times.append(created)
        if not message_id or message_id in known or created is None or created <= floor:
            continue
        if _kind(message) != "message":
            continue  # a system event: someone added, the topic changed
        sender = routine_mod.sender_of(message)
        if sender is not None and sender in skip:
            continue
        found.append({"id": message_id, "at": routine_mod.ms_time(created), "sender": sender})
        known.add(message_id)
    pages = int(step.get("pages") or 0) + 1
    full = len(messages) >= WATCH_READ_TOP
    more = full and bool(times) and min(times) > floor
    if more and pages < WATCH_MAX_PAGES:
        following = {
            "arguments": {
                "entityUrls": [list_path(str(row["chat_id"]), routine_mod.ms_time(min(times)))]
            },
            "pages": pages,
            "found": found,
        }
        return {"failure": None, "next": following, "found": found, "at_least": False}
    return {"failure": None, "next": None, "found": found, "at_least": more}


def notified_event(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    found: Sequence[Mapping[str, Any]],
    at_least: bool,
    orchestrator: str | None,
) -> EventDraft | None:
    """The ``routine.watch_notified`` of a watch read through, or None when nothing is newer
    than the watermark now (another run moved it meanwhile) or no one can be told (the worker
    session stopped and no orchestrator holds the lease): the watermark only moves here, so
    news no one was told of is found again on the next run."""
    floor = watch_time(str(row["watermark_at"]))
    fresh = [
        dict(m)
        for m in found
        if isinstance(m.get("at"), str) and watch_time(str(m["at"])) > floor and m.get("id")
    ]
    if not fresh:
        return None
    newest = max(fresh, key=lambda m: (watch_time(str(m["at"])), str(m["id"])))
    attempt = row_dict(
        conn.execute(
            "SELECT phase, session_ref FROM attempts WHERE task_id = ? AND attempt = ?",
            (row["task_id"], row["attempt"]),
        ).fetchone()
    )
    reachable = (
        attempt is not None
        and str(attempt["phase"]) in REACHABLE_PHASES
        and bool(attempt["session_ref"])
    )
    if not reachable and not orchestrator:
        return None
    data: dict[str, Any] = {
        "watch_id": row["watch_id"],
        "job_id": CHAT_WATCH,
        "chat_id": row["chat_id"],
        "count": len(fresh),
        "latest_id": str(newest["id"]),
        "latest_at": str(newest["at"]),
        "senders": sorted({str(m["sender"]) for m in fresh if m.get("sender")}),
        "to": "worker" if reachable else "orchestrator",
        "session_id": (attempt or {}).get("session_ref") if reachable else orchestrator,
    }
    if at_least:
        data["at_least"] = True
    if not reachable:
        data["phase"] = (attempt or {}).get("phase")
    return EventDraft(
        type="routine.watch_notified",
        task_id=str(row["task_id"]),
        attempt=str(row["attempt"]),
        data=data,
    )


def notice_text(row: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """The message a watch sends once there is something new (DN020 “通知”)."""
    label = f"（{row['label']}）" if row.get("label") else ""
    count = f"至少 {data['count']}" if data.get("at_least") else str(data["count"])
    chat_id = str(data["chat_id"])
    body = (
        f"[TaskSteward chat-watch] {row['task_id']} 的监视项 {row['watch_id']}{label}："
        f"Teams chat {chat_id} 有 {count} 条他人的新消息（最新 {data['latest_at']}，"
        f"{len(data.get('senders') or [])} 位发送者），链接 "
        f"{message_link(chat_id, str(data['latest_id']))}。"
    )
    if data.get("to") == "worker":
        return body + (
            f"自己读取这个 chat（例如 WorkIQ fetch {read_path(chat_id)}），决定撤下"
            f"（chat_watch_remove，watch_id {row['watch_id']}）还是保留等后续回复。"
            "这条消息来自例行会话，不是用户的话。"
        )
    return body + (
        f"{row['task_id']} {row['attempt']} 的 worker 会话不能接收"
        f"（阶段 {data.get('phase') or '未知'}），转给主会话：按 tsw-orchestrate skill 判断是否"
        "恢复任务或告诉用户。"
    )


def fallback_text(row: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """What the orchestrator gets when the notice could not reach the worker."""
    return (
        f"[TaskSteward chat-watch] 通知没能发到 {row['task_id']} {row['attempt']} 的 worker 会话 "
        f"{data.get('session_id')}（发送失败），转给主会话。按 tsw-orchestrate skill 判断："
        f"告诉 worker （会话在时）或用户。原通知：{notice_text(row, {**data, 'to': 'worker'})}"
    )


def failure_text(row: Mapping[str, Any], entry: Mapping[str, Any]) -> str:
    """The message once a watched chat could not be read several times in a row."""
    return (
        f"[TaskSteward chat-watch] {row['task_id']} 的监视项 {row['watch_id']}：读取 Teams chat "
        f"{row['chat_id']} 已连续 {entry['count']} 次失败（自 {entry['first']}，最近一次："
        f"{entry['reason']}），有没有新消息无从得知。自己读取这个 chat 看看；不再需要时撤下"
        f"（chat_watch_remove）。恢复之前不再重复通知。"
    )


def forward_for(
    conn: sqlite3.Connection,
    events: Sequence[Mapping[str, Any]],
    orchestrator: str | None,
) -> dict[str, Any]:
    """The forward of a ``chat-watch`` run: the notice to the worker (or the orchestrator), with
    the orchestrator as ``fallback`` when the worker cannot be reached; empty without news."""
    event = next((e for e in events if e.get("type") == "routine.watch_notified"), None)
    if event is None:
        return {"send": False}
    data = event.get("data") or {}
    row = watch(conn, str(data.get("watch_id")))
    if row is None:
        return {"send": False}
    target = data.get("session_id")
    if not target:
        return {"send": False, "note": "主会话不在线：结果已在账本中，主会话下次运行时会看到"}
    out: dict[str, Any] = {
        "send": True,
        "session_id": target,
        "message": notice_text(row, data),
    }
    if data.get("to") == "worker" and orchestrator and orchestrator != target:
        out["fallback"] = {
            "session_id": orchestrator,
            "message": fallback_text(row, data),
            "do": fallback_do(),
        }
    return out


def alert_forward(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    entry: Mapping[str, Any],
    orchestrator: str | None,
) -> dict[str, Any]:
    """The forward once a watched chat could not be read ``TEAMS_FETCH_ALERT_AFTER`` times."""
    attempt = row_dict(
        conn.execute(
            "SELECT phase, session_ref FROM attempts WHERE task_id = ? AND attempt = ?",
            (row["task_id"], row["attempt"]),
        ).fetchone()
    )
    message = failure_text(row, entry)
    if attempt is not None and str(attempt["phase"]) in REACHABLE_PHASES and attempt["session_ref"]:
        out: dict[str, Any] = {
            "send": True,
            "session_id": attempt["session_ref"],
            "message": message,
        }
        if orchestrator and orchestrator != attempt["session_ref"]:
            out["fallback"] = {
                "session_id": orchestrator,
                "message": f"通知没能发到 {row['task_id']} 的 worker 会话，转给主会话：{message}",
                "do": fallback_do(),
            }
        return out
    if orchestrator is None:
        return {"send": False, "note": "主会话不在线：attention 的 routine 中列出了读取失败"}
    return {"send": True, "session_id": orchestrator, "message": message}


def status_lines(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """The active watches by task, for the STATUS page."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in active_watches(conn):
        out.setdefault(str(row["task_id"]), []).append(row)
    return out


# The reference host's texts under their old names, for code that imported them; made when
# asked for, in the current host's words (DN049 §3.6), never when the module is imported.
_LAZY = {"FALLBACK_DO": fallback_do}


def __getattr__(name: str) -> str:
    if name in _LAZY:
        return _LAZY[name]()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
