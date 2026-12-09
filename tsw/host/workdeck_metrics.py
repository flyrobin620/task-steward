"""Usage metrics for an embedding portal: ``GET /workdeck/metrics`` (DN018 §2a, T427).

The contract is the embedding portal's (workdeck DN018 §3, decision 0051): the plugin serves a
Prometheus scrape page in the text format, and its manifest's ``metrics.families`` lists the
families and label values the portal's daemon takes; nothing else leaves the machine. The page
holds counts only, from the projection the Dashboard reads: never a title, a question, a
repository name or any other text.

=======================  =====================================  ==================================
family                   labels                                 what it counts
=======================  =====================================  ==================================
``tsw_tasks``            ``status`` (the task states),          tasks in each state and kind
                         ``kind`` (``research``, ``design``,
                         ``code``)
``tsw_questions_open``   none                                   questions waiting on the user
``tsw_follow_ups_open``  none                                   open follow-ups
``tsw_workers``          ``phase`` (``standby``,                worker sessions of the current
                         ``starting``, ``live``)                attempt of an unfinished task:
                                                                bound, or being created
``tsw_repos_active``     none                                   repositories with a task in
                                                                progress, as a number
=======================  =====================================  ==================================

Every state and kind is written, zero included, so a chart shows a state going to zero. Values
outside the declared lists (a state a newer ledger has and this code does not) are left out:
the portal would drop them anyway. Reading is all this does; nothing is written to the ledger.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from tsw.machine.model import KINDS_ALLOWED, OCCUPYING, STATES

METRICS_PATH = "/workdeck/metrics"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
PHASES = ("standby", "starting", "live")
# Tasks whose worker has finished: submitted, accepted, cancelled or archived.
FINISHED = frozenset({"done", "accepted", "cancelled", "archived"})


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
        },
    }


def _count(conn: sqlite3.Connection, sql: str, *args: Any) -> int:
    row = conn.execute(sql, args).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def page(conn: sqlite3.Connection) -> str:
    """The scrape page: every declared family with its counts."""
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
    return "\n".join(lines) + "\n"
