"""Usage metrics for an embedding portal: ``GET /workdeck/metrics`` (DN018 §2a, T427).

The contract is the embedding portal's (workdeck DN018 §3, decision 0051): the plugin serves a
Prometheus scrape page in the text format, and its manifest's ``metrics.families`` lists the
families and label values the portal's daemon takes; nothing else leaves the machine. The page
holds counts only, from the projection the Dashboard reads: never a title, a question, a
repository name or any other text.

=====================================  ===============================  ===========================
family                                 labels                           what it counts
=====================================  ===============================  ===========================
``tsw_tasks``                          ``status`` (the task states),    tasks in each state and
                                       ``kind`` (``research``,          kind
                                       ``design``, ``code``)
``tsw_questions_open``                 none                             questions waiting on the
                                                                        user
``tsw_follow_ups_open``                none                             open follow-ups
``tsw_workers``                        ``phase`` (``standby``,          worker sessions of the
                                       ``starting``, ``live``)          current attempt of an
                                                                        unfinished task: bound, or
                                                                        being created
``tsw_repos_active``                   none                             repositories with a task in
                                                                        progress, as a number
``tsw_tasks_oldest_age_seconds``       ``status`` (not ``accepted``,    seconds since the oldest
                                       ``cancelled``, ``archived``)     last change in each state
``tsw_tasks_completed_total``          ``kind``, ``outcome``            tasks accepted, or
                                       (``accepted``, ``cancelled``)    cancelled (archived from
                                                                        ``cancelled`` included)
``tsw_questions_answered_total``       ``kind`` (``in_session``,        resolved questions; an
                                       ``escalation``), ``within``      in-session one answered in
                                                                        the session by the time to
                                                                        the user's first reply
``tsw_questions_open_age_seconds``     none                             seconds the oldest pending
                                                                        in-session question waited
``tsw_follow_ups``                     ``status``, ``kind``, ``age``    follow-ups
``tsw_review_rounds_total``            ``verdict``, ``reviewer``        review rounds with a verdict
``tsw_review_findings``                ``severity``, ``disposition``    findings and what became of
                                                                        them
``tsw_review_budget_exhausted_total``  none                             review budgets used up
``tsw_spares``                         ``status``                       the spare-session pool
``tsw_spares_idle_oldest_seconds``     none                             seconds the longest
                                                                        available spare has waited
``tsw_attempts``                       ``purpose``, ``phase``           attempts
``tsw_scheduler_lease``                ``state`` (``held``,             1 on the lease's state, 0
                                       ``expired``, ``none``)           on the others
``tsw_input_handoffs_total``           none                             in-session questions handed
                                                                        off
``tsw_session_messages_total``         none                             recorded session messages
``tsw_session_messages_via_total``     ``via`` (``workdeck``,           of those, the ones whose
                                       ``dashboard``)                   way in was recorded
=====================================  ===============================  ===========================

Families whose name ends in ``_total`` are counters: counts of ledger facts that never go away.
Every combination of declared values is written, zero included, so a chart shows a value going to
zero. Values outside the declared lists (a state a newer ledger has and this code does not) are
left out: the portal would drop them anyway. Ages are whole seconds from ``now``; a time that does
not parse (an imported task may carry one) is left out, and an age is never negative. Reading is
all this does; nothing is written to the ledger.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, cast

from tsw.config import SEVERITIES
from tsw.lease import LEASE_NAME, TIME_FORMAT
from tsw.machine.ask_user import MESSAGE_VIA
from tsw.machine.follow_up import KINDS as FOLLOW_UP_KINDS
from tsw.machine.model import KINDS_ALLOWED, OCCUPYING, STATES
from tsw.machine.worker import VERDICTS

METRICS_PATH = "/workdeck/metrics"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
PHASES = ("standby", "starting", "live")
# Tasks whose worker has finished: submitted, accepted, cancelled or archived.
FINISHED = frozenset({"done", "accepted", "cancelled", "archived"})
# The states whose oldest task has an age worth charting: every state a task can still leave.
AGE_STATES = tuple(s for s in STATES if s not in ("accepted", "cancelled", "archived"))
OUTCOMES = ("accepted", "cancelled")
QUESTION_KINDS = ("in_session", "escalation")
# How long an answer took: the upper bound of each bucket in seconds, then the rest.
WITHIN_BOUNDS = (("5m", 300), ("30m", 1800), ("2h", 7200), ("12h", 43200))
WITHIN = (*(name for name, _ in WITHIN_BOUNDS), "longer", "unknown")
FOLLOW_UP_STATUSES = ("open", "converted", "dismissed")
FOLLOW_UP_AGES = ("lt7d", "lt30d", "older")
DAY = 86400
# Review adapters by their session ID only (never the model); any other counts as ``other``.
REVIEWERS = ("codex-app-server", "claude-headless", "copilot-cli", "codex-exec", "other")
# A finding's disposition, else its triage action; ``untriaged`` before either.
DISPOSITIONS = ("fix", "reject", "defer", "overruled", "deferred_approved", "untriaged")
SPARE_STATUSES = (
    "starting",
    "available",
    "not_created",
    "claimed",
    "lost",
    "closed",
    "retire_failed",
)
ATTEMPT_PURPOSES = ("dispatch", "prestart", "unknown")
ATTEMPT_PHASES = ("planned", "starting", "standby", "live", "stopped", "replaced", "closed")
LEASE_STATES = ("held", "expired", "none")
MESSAGE_VIAS = tuple(MESSAGE_VIA)


def declaration() -> dict[str, Any]:
    """The manifest's ``metrics`` entry: the page and every family with its label values."""
    return {
        "path": METRICS_PATH,
        "families": {
            "tsw_tasks": {"labels": {"status": list(STATES), "kind": list(KINDS_ALLOWED)}},
            "tsw_questions_open": {},
            "tsw_follow_ups_open": {},
            "tsw_workers": {"labels": {"phase": list(PHASES)}},
            "tsw_repos_active": {},
            "tsw_tasks_oldest_age_seconds": {"labels": {"status": list(AGE_STATES)}},
            "tsw_tasks_completed_total": {
                "labels": {"kind": list(KINDS_ALLOWED), "outcome": list(OUTCOMES)}
            },
            "tsw_questions_answered_total": {
                "labels": {"kind": list(QUESTION_KINDS), "within": list(WITHIN)}
            },
            "tsw_questions_open_age_seconds": {},
            "tsw_follow_ups": {
                "labels": {
                    "status": list(FOLLOW_UP_STATUSES),
                    "kind": list(FOLLOW_UP_KINDS),
                    "age": list(FOLLOW_UP_AGES),
                }
            },
            "tsw_review_rounds_total": {
                "labels": {"verdict": list(VERDICTS), "reviewer": list(REVIEWERS)}
            },
            "tsw_review_findings": {
                "labels": {"severity": list(SEVERITIES), "disposition": list(DISPOSITIONS)}
            },
            "tsw_review_budget_exhausted_total": {},
            "tsw_spares": {"labels": {"status": list(SPARE_STATUSES)}},
            "tsw_spares_idle_oldest_seconds": {},
            "tsw_attempts": {
                "labels": {"purpose": list(ATTEMPT_PURPOSES), "phase": list(ATTEMPT_PHASES)}
            },
            "tsw_scheduler_lease": {"labels": {"state": list(LEASE_STATES)}},
            "tsw_input_handoffs_total": {},
            "tsw_session_messages_total": {},
            "tsw_session_messages_via_total": {"labels": {"via": list(MESSAGE_VIAS)}},
        },
    }


def _count(conn: sqlite3.Connection, sql: str, *args: Any) -> int:
    row = conn.execute(sql, args).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _time(value: Any) -> datetime | None:
    """A ledger time, or None when it does not parse (imported tasks may carry other forms)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _age(now: datetime, values: Iterable[Any]) -> int:
    """Whole seconds since the oldest time that parses; 0 when none does, never negative."""
    times = [t for t in (_time(v) for v in values) if t is not None]
    return max(0, int((now - min(times)).total_seconds())) if times else 0


def _within(asked: Any, responded: Any) -> str:
    """The bucket of the time an answer took; ``unknown`` when a time is missing or reversed."""
    start, end = _time(asked), _time(responded)
    if start is None or end is None or end < start:
        return "unknown"
    took = (end - start).total_seconds()
    return next((name for name, bound in WITHIN_BOUNDS if took <= bound), "longer")


def _reviewer(value: Any) -> str:
    """The reviewer's adapter ID when it is a known one, else ``other``; never the model."""
    try:
        reviewer: Any = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "other"
    session: Any = (
        cast("dict[str, Any]", reviewer).get("session") if isinstance(reviewer, dict) else None
    )
    return session if isinstance(session, str) and session in REVIEWERS else "other"


def _family(
    name: str,
    kind: str,
    help_text: str,
    labels: Sequence[tuple[str, Sequence[str]]],
    counts: Mapping[Any, int] | int,
) -> list[str]:
    """A family's lines: every combination of the label values (a single label's key is the
    value, several labels' a tuple), zero when ``counts`` lacks it; ``counts`` is the number
    itself for a family without labels."""
    lines = [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
    if isinstance(counts, int):
        return [*lines, f"{name} {counts}"]
    combos: list[tuple[str, ...]] = [()]
    for _, values in labels:
        combos = [(*c, v) for c in combos for v in values]
    for combo in combos:
        key: Any = combo[0] if len(combo) == 1 else combo
        text = ",".join(f'{n}="{v}"' for (n, _), v in zip(labels, combo, strict=True))
        lines.append(f"{name}{{{text}}} {int(counts.get(key, 0))}")
    return lines


def page(conn: sqlite3.Connection, now: datetime | None = None) -> str:
    """The scrape page: every declared family with its counts; ages are measured from ``now``
    (the current time when not given)."""
    now = now if now is not None else datetime.now(timezone.utc)
    tasks = {
        (str(r[0]), str(r[1])): int(r[2])
        for r in conn.execute("SELECT status, kind, COUNT(*) FROM tasks GROUP BY status, kind")
    }
    # A finished task's attempt keeps its phase (``live`` until the session is archived), so only
    # the current attempt of a task that is not finished counts as a worker.
    finished = sorted(FINISHED)
    workers = {
        str(r[0]): int(r[1])
        for r in conn.execute(
            "SELECT a.phase, COUNT(*) FROM attempts a "
            "JOIN tasks t ON t.task_id = a.task_id AND t.current_attempt = a.attempt "
            "WHERE (a.session_ref IS NOT NULL OR a.phase = 'starting') "
            f"AND t.status NOT IN ({','.join('?' for _ in finished)}) GROUP BY a.phase",
            finished,
        )
    }
    questions = _count(conn, "SELECT COUNT(*) FROM input_requests WHERE status = 'pending'")
    follow_ups = _count(conn, "SELECT COUNT(*) FROM follow_ups WHERE status = 'open'")
    occupying = sorted(OCCUPYING)
    marks = ",".join("?" for _ in occupying)
    active = _count(
        conn, f"SELECT COUNT(DISTINCT repo) FROM tasks WHERE status IN ({marks})", *occupying
    )
    lines = ["# HELP tsw_tasks Tasks in each state and kind.", "# TYPE tsw_tasks gauge"]
    for status in STATES:
        for kind in KINDS_ALLOWED:
            count = tasks.get((status, kind), 0)
            lines.append(f'tsw_tasks{{status="{status}",kind="{kind}"}} {count}')
    lines += [
        "# HELP tsw_questions_open Questions waiting on the user.",
        "# TYPE tsw_questions_open gauge",
        f"tsw_questions_open {questions}",
        "# HELP tsw_follow_ups_open Open follow-ups.",
        "# TYPE tsw_follow_ups_open gauge",
        f"tsw_follow_ups_open {follow_ups}",
        "# HELP tsw_workers Worker sessions of unfinished tasks, bound or being created, by phase.",
        "# TYPE tsw_workers gauge",
    ]
    lines += [f'tsw_workers{{phase="{phase}"}} {workers.get(phase, 0)}' for phase in PHASES]
    lines += [
        "# HELP tsw_repos_active Repositories with a task in progress.",
        "# TYPE tsw_repos_active gauge",
        f"tsw_repos_active {active}",
    ]
    _tasks_and_questions(lines, conn, now)
    _reviews(lines, conn)
    _sessions(lines, conn, now)
    return "\n".join(lines) + "\n"


def _tasks_and_questions(lines: list[str], conn: sqlite3.Connection, now: datetime) -> None:
    """DN018 §2a S1–S4: task ages and completions, answer times, follow-ups."""
    changed: dict[str, list[Any]] = {}
    for r in conn.execute(
        "SELECT status, COALESCE(NULLIF(last_record, ''), last_activity) FROM tasks"
    ):
        changed.setdefault(str(r[0]), []).append(r[1])
    lines += _family(
        "tsw_tasks_oldest_age_seconds",
        "gauge",
        "Seconds since the oldest last change of a task in each state.",
        [("status", AGE_STATES)],
        {s: _age(now, changed.get(s, ())) for s in AGE_STATES},
    )
    completed: Counter[tuple[str, str]] = Counter()
    for r in conn.execute(
        "SELECT kind, "
        "SUM(CASE WHEN accepted_at IS NOT NULL THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'cancelled' "
        "OR (status = 'archived' AND previous_status = 'cancelled') THEN 1 ELSE 0 END) "
        "FROM tasks GROUP BY kind"
    ):
        completed[(str(r[0]), "accepted")] += int(r[1] or 0)
        completed[(str(r[0]), "cancelled")] += int(r[2] or 0)
    lines += _family(
        "tsw_tasks_completed_total",
        "counter",
        "Tasks accepted, or cancelled.",
        [("kind", KINDS_ALLOWED), ("outcome", OUTCOMES)],
        completed,
    )
    # A resolved question counts once, in a bucket fixed when it was resolved: an in-session
    # question answered in the session by the time to the user's first reply there (set before
    # the answer); one resolved otherwise (handed off, answered by the main session) and every
    # escalation, which carries no times, as ``unknown``. A late reply does not move it.
    answered: Counter[tuple[str, str]] = Counter(
        ("in_session", _within(r[0], r[1]) if r[2] and r[1] is not None else "unknown")
        for r in conn.execute(
            "SELECT s.asked_at, s.responded_at, s.answered_in_session FROM in_session_requests s "
            "JOIN input_requests i ON i.request_id = s.request_id "
            "WHERE i.kind = 'in_session' AND i.status = 'resolved'"
        )
    )
    answered[("escalation", "unknown")] += _count(
        conn,
        "SELECT COUNT(*) FROM input_requests WHERE kind = 'escalation' AND status = 'resolved'",
    )
    lines += _family(
        "tsw_questions_answered_total",
        "counter",
        "Answered questions by the time the answer took.",
        [("kind", QUESTION_KINDS), ("within", WITHIN)],
        answered,
    )
    pending = conn.execute(
        "SELECT s.asked_at FROM in_session_requests s "
        "JOIN input_requests i ON i.request_id = s.request_id WHERE i.status = 'pending'"
    )
    lines += _family(
        "tsw_questions_open_age_seconds",
        "gauge",
        "Seconds the oldest pending in-session question has waited.",
        [],
        _age(now, (r[0] for r in pending)),
    )
    follow: Counter[tuple[str, str, str]] = Counter()
    for r in conn.execute("SELECT status, kind, recorded_at FROM follow_ups"):
        recorded = _time(r[2])
        if recorded is None:
            continue
        days = (now - recorded).total_seconds() / DAY
        age = "lt7d" if days < 7 else "lt30d" if days < 30 else "older"
        follow[(str(r[0]), str(r[1]), age)] += 1
    lines += _family(
        "tsw_follow_ups",
        "gauge",
        "Follow-ups by status, kind and age.",
        [("status", FOLLOW_UP_STATUSES), ("kind", FOLLOW_UP_KINDS), ("age", FOLLOW_UP_AGES)],
        follow,
    )


def _reviews(lines: list[str], conn: sqlite3.Connection) -> None:
    """DN018 §2a S5, S6: review rounds, findings and used-up budgets."""
    rounds: Counter[tuple[str, str]] = Counter(
        (str(r[0]), _reviewer(r[1]))
        for r in conn.execute(
            "SELECT verdict, reviewer FROM review_rounds WHERE verdict IS NOT NULL"
        )
    )
    lines += _family(
        "tsw_review_rounds_total",
        "counter",
        "Review rounds with a verdict, by verdict and reviewer.",
        [("verdict", VERDICTS), ("reviewer", REVIEWERS)],
        rounds,
    )
    findings: Counter[tuple[str, str]] = Counter(
        (str(r[0]), "untriaged" if r[1] is None else str(r[1]))
        for r in conn.execute("SELECT severity, COALESCE(disposition, action) FROM findings")
    )
    lines += _family(
        "tsw_review_findings",
        "gauge",
        "Review findings by severity and disposition.",
        [("severity", SEVERITIES), ("disposition", DISPOSITIONS)],
        findings,
    )
    lines += _family(
        "tsw_review_budget_exhausted_total",
        "counter",
        "Review budgets used up.",
        [],
        _count(conn, "SELECT COUNT(*) FROM judgments WHERE trigger = 'review.budget_exhausted'"),
    )


def _sessions(lines: list[str], conn: sqlite3.Connection, now: datetime) -> None:
    """DN018 §2a S7–S10, S12: spares, attempts, the lease, handoffs and session messages."""
    spares = {
        str(r[0]): int(r[1])
        for r in conn.execute("SELECT status, COUNT(*) FROM spares GROUP BY status")
    }
    lines += _family(
        "tsw_spares",
        "gauge",
        "Spare sessions by status.",
        [("status", SPARE_STATUSES)],
        spares,
    )
    idle = conn.execute("SELECT created_at FROM spares WHERE status = 'available'")
    lines += _family(
        "tsw_spares_idle_oldest_seconds",
        "gauge",
        "Seconds the longest-waiting available spare session has waited since it was created.",
        [],
        _age(now, (r[0] for r in idle)),
    )
    attempts: Counter[tuple[str, str]] = Counter()
    for r in conn.execute("SELECT purpose, phase, COUNT(*) FROM attempts GROUP BY purpose, phase"):
        purpose = str(r[0]) if r[0] in ("dispatch", "prestart") else "unknown"
        attempts[(purpose, str(r[1]))] += int(r[2])
    lines += _family(
        "tsw_attempts",
        "gauge",
        "Attempts by purpose and phase.",
        [("purpose", ATTEMPT_PURPOSES), ("phase", ATTEMPT_PHASES)],
        attempts,
    )
    row = conn.execute(
        "SELECT holder_session, expires_at FROM leases WHERE name = ?", (LEASE_NAME,)
    ).fetchone()
    if row is None or row[0] is None:
        state = "none"
    else:
        expires = _time(row[1])
        state = "expired" if expires is None or expires <= now else "held"
    lines += _family(
        "tsw_scheduler_lease",
        "gauge",
        "The scheduling lease: 1 on its current state, 0 on the others.",
        [("state", LEASE_STATES)],
        {state: 1},
    )
    lines += _family(
        "tsw_input_handoffs_total",
        "counter",
        "In-session questions handed off.",
        [],
        _count(conn, "SELECT COUNT(*) FROM in_session_requests WHERE handed_off_at IS NOT NULL"),
    )
    # The way in is recorded after the message itself, so a label on one counter would move a
    # message from one series to another; two counters of facts that only grow do not.
    lines += _family(
        "tsw_session_messages_total",
        "counter",
        "Recorded session messages.",
        [],
        _count(conn, "SELECT COUNT(*) FROM session_messages"),
    )
    via: Counter[str] = Counter()
    for r in conn.execute(
        "SELECT v.via, COUNT(*) FROM session_messages m "
        "JOIN session_message_via v ON v.message_id = m.message_id GROUP BY v.via"
    ):
        if r[0] in MESSAGE_VIAS:
            via[str(r[0])] += int(r[1])
    lines += _family(
        "tsw_session_messages_via_total",
        "counter",
        "Recorded session messages whose way in was recorded, by that way.",
        [("via", MESSAGE_VIAS)],
        via,
    )
