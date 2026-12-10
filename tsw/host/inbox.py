"""The orchestrator's inbox of reportable events and the read-only ``attention`` self-check."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig
from tsw.errors import rejected
from tsw.events import Event, EventDraft, utc_now
from tsw.lease import require_lease
from tsw.machine import candidates as candidates_mod
from tsw.machine import follow_up as follow_up_mod
from tsw.machine import issue_scan as issue_scan_mod
from tsw.machine import routine as routine_mod
from tsw.machine import session_titles as session_titles_mod
from tsw.machine import spares as spares_mod
from tsw.machine.ask_user import handoff_due
from tsw.machine.guards import (
    code_cap_holders,
    code_cap_problems,
    dependency_problems,
    invalidated,
    topological,
)
from tsw.machine.model import OCCUPYING, loads
from tsw.storage.base import StorageBackend

# Always the orchestrator's to act on, whatever the configuration lists: a spare session that
# moved waits for the start message (DN038), also when no one held the lease to be woken.
ALWAYS_REPORTABLE = frozenset({"spare.moved"})


def reportable(config: EffectiveConfig) -> set[str]:
    return set(config.get("scheduling.wake.reportable_events") or []) | ALWAYS_REPORTABLE


def is_reportable(event: Event, kinds: set[str]) -> bool:
    """A reportable event for the orchestrator's inbox. A requirement change is news only when a
    worker recorded it from the user's words in its session (DN034 §2); the orchestrator's
    own ``task_update`` does not come back to it."""
    if event.type not in kinds:
        return False
    return event.type != "task.requirement_changed" or event.actor.get("role") == "worker"


def acked(conn: sqlite3.Connection) -> set[int]:
    return {int(r["sequence"]) for r in conn.execute("SELECT sequence FROM inbox_acks")}


def inbox(
    conn: sqlite3.Connection, storage: StorageBackend, config: EffectiveConfig, limit: int = 50
) -> list[dict[str, Any]]:
    """Reportable events not yet acknowledged, oldest first."""
    kinds = reportable(config)
    done = acked(conn)
    out: list[dict[str, Any]] = []
    for event in storage.read(since=0):
        if is_reportable(event, kinds) and event.sequence not in done:
            out.append(_summary(event))
            if len(out) >= limit:
                break
    return out


def _summary(event: Event) -> dict[str, Any]:
    return {
        "sequence": event.sequence,
        "type": event.type,
        "task_id": event.task_id,
        "time": event.time,
        "data": dict(event.data),
    }


def ack(
    sequences: Sequence[Any],
    *,
    actor: Mapping[str, Any],
    config: EffectiveConfig,
    session_id: str | None,
    machine: str,
) -> Command:
    """Acknowledge reportable events; like every orchestrator write it needs the lease (G-LEASE)."""
    if not sequences or not all(isinstance(s, int) and not isinstance(s, bool) for s in sequences):
        raise rejected("sequences 应为非空整数数组", reason="invalid_input", field="sequences")

    def build(ctx: CommitContext) -> list[EventDraft]:
        if not session_id:
            raise rejected("主会话工具需要会话 ID", reason="lease_missing")
        require_lease(ctx.conn, session_id, machine, ctx.now)
        kinds = reportable(config)
        wanted = set(sequences)
        found = {
            e.sequence: e for e in ctx.storage.read(since=min(wanted) - 1) if e.sequence in wanted
        }
        missing = sorted(s for s in wanted if s not in found or not is_reportable(found[s], kinds))
        if missing:
            raise rejected("只能确认可回传的事件", reason="not_reportable", sequences=missing)
        fresh = sorted(wanted - acked(ctx.conn))
        if not fresh:
            return []
        return [EventDraft(type="orchestrator.inbox_acked", data={"sequences": fresh})]

    return Command(
        actor=actor, input={"op": "inbox_ack", "sequences": sorted(sequences)}, build=build
    )


def reduce_acked(conn: sqlite3.Connection, event: Event) -> None:
    for sequence in event.data["sequences"]:
        conn.execute("INSERT OR IGNORE INTO inbox_acks(sequence) VALUES(?)", (int(sequence),))


def attention(
    conn: sqlite3.Connection,
    storage: StorageBackend,
    config: EffectiveConfig,
    routine_cache: Mapping[str, Any] | None = None,
    now: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """What needs the orchestrator now. Read-only: it never changes state or times.

    ``routine_cache`` is the routine session's run record (``cache/routine.json``); without it the
    routine session's state is judged from the ledger alone.
    """
    items: dict[str, list[dict[str, Any]]] = {
        "judgments": [
            {"item_id": r["item_id"], "task_id": r["task_id"], "trigger": r["trigger"]}
            for r in conn.execute("SELECT * FROM judgments WHERE status = 'open' ORDER BY item_id")
        ],
        # A question still waiting in a worker's session is the worker's and the user's: the
        # orchestrator sees that it is open, not what it asks (DN016 §5).
        "pending_input": [
            {
                "request_id": r["request_id"],
                "task_id": r["task_id"],
                "kind": r["kind"],
                **(
                    {"channel": "in-session", "handoff_after": r["handoff_after"]}
                    if r["kind"] == "in_session" and r["handed_off_at"] is None
                    else {"question": r["question"]}
                ),
            }
            for r in conn.execute(
                "SELECT r.*, s.handoff_after, s.handed_off_at FROM input_requests r "
                "LEFT JOIN in_session_requests s ON s.request_id = r.request_id "
                "WHERE r.status = 'pending'"
            )
        ],
        "handoff_due": [
            {"request_id": r["request_id"], "task_id": r["task_id"]}
            for r in handoff_due(conn, utc_now())
        ],
        "reconcile": [
            {"task_id": r["task_id"], "attempt": r["attempt"], "session_name": r["session_name"]}
            for r in conn.execute("SELECT * FROM attempts WHERE phase = 'starting'")
        ],
        "needs_stop": [],
        "stale": [
            {"task_id": r["task_id"]}
            for r in conn.execute("SELECT task_id FROM tasks WHERE stale = 1")
        ],
        "to_start": [],
        # Ready code tasks a full repository keeps from being dispatched (DN040).
        "code_cap": code_capped(conn, config),
        "needs_prestart": needs_prestart(conn, config),
        "verifying": [
            {"task_id": r["task_id"]}
            for r in conn.execute("SELECT task_id FROM tasks WHERE status = 'verifying'")
        ],
        "paused": [
            {"task_id": r["task_id"], "pause": loads(r["pause"], {})}
            for r in conn.execute("SELECT task_id, pause FROM tasks WHERE status = 'paused'")
        ],
        "inbox": [{"count": len(inbox(conn, storage, config, limit=1000))}],
        # Open follow-ups the user has not put off, or whose recheck date has come (DN036 §1).
        "follow_ups": follow_up_mod.due(conn, (now or utc_now())[:10]),
        # Preference candidates still waiting for the user to record or turn down (DN045).
        "preference_candidates": candidates_mod.open_ones(conn),
        "routine": routine_attention(conn, config, routine_cache or {}, now),
        # GitHub issues forwarded by issue-scan without a final disposition (DN050 §8).
        "issues": issue_scan_mod.unhandled_issues(conn),
        # Worker sessions whose title or archive has not caught up with the task (DN037).
        "sessions": session_titles_mod.due(conn, config),
        # The spare-session pool (DN038): what to add in the user's turn, what to retire.
        "spares": spare_attention(conn, config, now),
    }
    invalid = invalidated(conn)
    for row in conn.execute("SELECT task_id, status FROM tasks"):
        if row["status"] in OCCUPYING and row["task_id"] in invalid:
            items["needs_stop"].append({"task_id": row["task_id"]})
    for row in conn.execute("SELECT * FROM tasks WHERE status = 'ready'"):
        current = conn.execute(
            "SELECT phase FROM attempts WHERE task_id = ? AND attempt = ?",
            (row["task_id"], row["current_attempt"]),
        ).fetchone()
        if current is None or current["phase"] in ("planned", "replaced", "closed"):
            items["to_start"].append({"task_id": row["task_id"]})
    return items


def code_capped(conn: sqlite3.Connection, config: EffectiveConfig) -> list[dict[str, Any]]:
    """Ready code tasks that G-CAP refuses now, with or without a standby session: each with its
    full repositories (cap, tasks holding it), in registration order. The places held are read
    once for all of them."""
    found: list[dict[str, Any]] = []
    rows = conn.execute(
        "SELECT * FROM tasks WHERE status = 'ready' AND kind = 'code' ORDER BY registered_seq"
    ).fetchall()
    if not rows:
        return found
    holders = code_cap_holders(conn, config)
    for row in rows:
        problems = code_cap_problems(conn, config, row, holders)
        if problems:
            found.append({"task_id": row["task_id"], "repositories": problems})
    return found


def spare_running(session_ref: str | None, directory: Any = None) -> bool:
    """Whether the host still runs this session: its registry names it with an inbox (Claude
    Code: ``~/.claude/sessions``, CC038; the host's delivery, DN049 §3.9). Read-only."""
    if not session_ref:
        return False
    from tsw.host import delivery  # noqa: PLC0415 - read only here

    return bool(delivery.session_inbox().targets(session_ref, directory))


def spare_attention(
    conn: sqlite3.Connection,
    config: EffectiveConfig,
    now: str | None = None,
    directory: Any = None,
) -> list[dict[str, Any]]:
    """The spare pool when there is one or one is wanted (DN038): its target size, the
    sessions waiting (with whether the host runs them and how it holds them), those whose process
    is not running and that the main session has not checked yet (``verify``), how many to add in
    the user's turn (``needs``) and which to retire (``retire``: too old, surplus, pool off). A
    session whose process stopped (the app restarted) stays: the claim message wakes it (T380)."""
    enabled = bool(config.get("scheduling.spare.enabled"))
    target = int(config.get("scheduling.spare.count")) if enabled else 0
    when = now or utc_now()
    found = spares_mod.checked(conn)
    waiting: list[dict[str, Any]] = []
    verify: list[dict[str, Any]] = []
    retire: list[dict[str, Any]] = []
    starting = 0
    kept = 0
    for row in spares_mod.pool(conn):  # the newest first: the oldest are the surplus
        if row["status"] == "starting":
            starting += 1
            continue
        running = spare_running(row["session_ref"], directory)
        item = {
            "spare_id": row["spare_id"],
            "session_id": row["session_ref"],
            "created_at": row["created_at"],
            "running": running,
            "host": spares_mod.host_state(running, str(row["spare_id"]), found),
        }
        reason = None
        if not enabled:
            reason = "disabled"
        elif spares_mod.expired(row, config, when):
            reason = "age"
        elif kept + starting >= target:
            reason = "surplus"
        if reason is None:
            kept += 1
            waiting.append(item)
            if item["host"] == spares_mod.UNVERIFIED:
                verify.append(item)
        else:
            retire.append({**item, "reason": reason})
    needs = max(0, target - kept - starting)
    if not (waiting or retire or needs or starting):
        return []
    return [
        {
            "target": target,
            "enabled": enabled,
            "available": waiting,
            "verify": verify,
            "starting": starting,
            "needs": needs,
            "retire": retire,
        }
    ]


def routine_attention(
    conn: sqlite3.Connection,
    config: EffectiveConfig,
    cache: Mapping[str, Any],
    now: str | None = None,
) -> list[dict[str, Any]]:
    """The routine session when it needs the orchestrator (DN019 §7–§8): ``missing`` while
    tasks are being worked on, ``starting`` (to reconcile), ``attached`` (to detach),
    ``rotating`` (to archive and replace, DN019 §7), ``unarmed``
    or ``stale``, ``retiring`` once switched off (to disarm, then archive, T345); after it,
    ``fetch_failing`` for each Teams chat it has not been able to read several times in a row
    (T253)."""
    state = routine_mod.status(conn, config, now or utc_now(), cache)
    off = state["state"] in ("disabled", "retiring")
    failing = [] if off else routine_mod.failing_fetches(cache)
    if state["state"] in ("ok", "disabled"):
        return failing
    if state["state"] == "missing" and not working(conn):
        return failing
    return [state, *failing]


def working(conn: sqlite3.Connection) -> bool:
    """Whether the user has asked for work: some task has a session or is getting one."""
    return (
        conn.execute(
            "SELECT 1 FROM attempts WHERE phase IN ('starting', 'standby', 'live', 'stopped') "
            "LIMIT 1"
        ).fetchone()
        is not None
    )


# Attempt phases in which a task has a session or is getting one: a prestart is refused then.
_HAS_SESSION = ("starting", "standby", "live", "stopped")
# Dependency problems no upstream progress clears: a session prestarted for them would only wait.
_DEAD_DEPENDENCY = ("missing", "cancelled")


def needs_prestart(conn: sqlite3.Connection, config: EffectiveConfig) -> list[dict[str, Any]]:
    """Tasks a user turn should prestart a session for (DN035).

    A task qualifies when it is ``ready`` or waiting for a dependency and has no session yet.
    Ready tasks come first, then the waiting ones in dependency order (upstream first); the list
    is no longer than the standby places still free under ``scheduling.prestart.max_standby``.
    """
    if not config.get("scheduling.prestart.enabled"):
        return []
    standby = conn.execute(
        "SELECT COUNT(*) AS n FROM attempts WHERE phase = 'standby' "
        "OR (phase = 'starting' AND purpose = 'prestart')"
    ).fetchone()["n"]
    free = int(config.get("scheduling.prestart.max_standby")) - int(standby)
    if free <= 0:
        return []
    invalid = invalidated(conn)
    ready: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    # Waiting tasks that can never become ready: a missing or cancelled upstream, directly or
    # through a waiting upstream that has one. Upstream comes first in topological order.
    dead: set[str] = set()
    for row in topological(conn):
        if row["status"] not in ("ready", "waiting_dependency"):
            continue
        problems: list[dict[str, Any]] = []
        if row["status"] == "waiting_dependency":
            problems = dependency_problems(conn, str(row["task_id"]), invalid)
            if any(p["reason"] in _DEAD_DEPENDENCY or p["dep_id"] in dead for p in problems):
                dead.add(str(row["task_id"]))
                continue
        current = conn.execute(
            "SELECT phase FROM attempts WHERE task_id = ? AND attempt = ?",
            (row["task_id"], row["current_attempt"]),
        ).fetchone()
        if current is not None and current["phase"] in _HAS_SESSION:
            continue
        if row["status"] == "ready":
            ready.append({"task_id": row["task_id"], "status": "ready"})
            continue
        waiting.append(
            {
                "task_id": row["task_id"],
                "status": "waiting_dependency",
                "waiting_on": sorted(str(p["dep_id"]) for p in problems),
            }
        )
    return [*ready, *waiting][:free]
