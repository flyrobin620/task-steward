"""Usage metrics for an embedding portal from an in-memory projection (UC-DIRECT-016, DN018 §2a,
T427): the Prometheus page holds every declared family with counts only, every label value is one
the manifest declares, and no task title, repository name or question reaches it."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator

import pytest

from tsw.host import workdeck_metrics
from tsw.machine.model import KINDS_ALLOWED, STATES
from tsw.projection import SCHEMA_SQL

mark = pytest.mark
UC = "UC-DIRECT-016"
CANARY = "CANARY-tsw-metrics"
LINE = re.compile(r"^([a-z_]+)(?:\{([^}]*)\})? (\d+)$")


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    yield db
    db.close()


def task(conn: sqlite3.Connection, task_id: str, status: str, kind: str, repo: str) -> None:
    conn.execute(
        "INSERT INTO tasks(task_id, title, repo, kind, status, revision, version, spec_path, "
        "spec_sha256, registered_seq, last_activity, source_seq) "
        "VALUES (?, ?, ?, ?, ?, 1, 1, 's', 'h', 1, 't', 1)",
        (task_id, f"{CANARY} title {task_id}", repo, kind, status),
    )


def parse(page: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], int]:
    """The page's samples by name and labels; every non-comment line must parse."""
    out: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}
    for line in page.splitlines():
        if not line or line.startswith("#"):
            continue
        m = LINE.match(line)
        assert m, line
        labels = tuple(
            (k, v) for k, v in re.findall(r'([a-z_]+)="([a-z0-9_.-]+)"', m.group(2) or "")
        )
        out[(m.group(1), labels)] = int(m.group(3))
    return out


@mark.use_case(UC)
def test_the_declaration_lists_every_state_kind_and_phase() -> None:
    d = workdeck_metrics.declaration()
    assert d["path"] == "/workdeck/metrics"
    fams = d["families"]
    assert fams["tsw_tasks"]["labels"] == {"status": list(STATES), "kind": list(KINDS_ALLOWED)}
    assert fams["tsw_workers"]["labels"] == {"phase": ["standby", "starting", "live"]}
    assert set(fams) == {
        "tsw_tasks",
        "tsw_questions_open",
        "tsw_follow_ups_open",
        "tsw_workers",
        "tsw_repos_active",
    }
    # workdeck's rules for a declaration (its DN018 §3): names, at most 32 values, tokens only
    for name, fam in fams.items():
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) and not name.startswith("workdeck_")
        for values in fam.get("labels", {}).values():
            assert 0 < len(values) <= 32
            assert all(re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,31}", v) for v in values)


@mark.use_case(UC)
def test_the_page_counts_tasks_questions_follow_ups_workers_and_repositories(
    conn: sqlite3.Connection,
) -> None:
    task(conn, "T001", "in_progress", "code", f"repo-{CANARY}-a")
    task(conn, "T002", "in_progress", "code", f"repo-{CANARY}-b")
    task(conn, "T003", "waiting_user", "design", f"repo-{CANARY}-a")
    task(conn, "T004", "done", "research", f"repo-{CANARY}-c")
    conn.execute(
        "INSERT INTO input_requests(request_id, task_id, kind, status, question, binding) "
        "VALUES ('Q-1', 'T003', 'in_session', 'pending', ?, '{}'), "
        "('Q-2', 'T003', 'in_session', 'resolved', ?, '{}')",
        (CANARY, CANARY),
    )
    conn.execute(
        "INSERT INTO follow_ups(follow_up_id, task_id, revision, kind, title, detail, status, "
        "recorded_seq, recorded_at, recorded_by) VALUES "
        "('F-1', 'T004', 1, 'idea', ?, ?, 'open', 1, 't', 'w'), "
        "('F-2', 'T004', 1, 'idea', ?, ?, 'dismissed', 1, 't', 'w')",
        (CANARY, CANARY, CANARY, CANARY),
    )
    task(conn, "T005", "accepted", "code", f"repo-{CANARY}-a")
    for t, a, phase, ref in (
        ("T001", "a1", "live", "s1"),
        ("T002", "a1", "standby", "s2"),
        ("T004", "a1", "stopped", "s3"),
        ("T003", "a1", "live", "s4"),
        # a worker being created has no session reference yet (attempt_start_requested)
        ("T003", "a2", "starting", None),
        # a finished task's attempt stays live until its session is archived: not a worker
        ("T005", "a1", "live", "s5"),
    ):
        conn.execute(
            "INSERT INTO attempts(task_id, attempt, phase, session_ref) VALUES (?, ?, ?, ?)",
            (t, a, phase, ref),
        )
    # T003's current attempt is a2: its replaced a1 is not counted either
    for t, a in (("T001", "a1"), ("T002", "a1"), ("T003", "a2"), ("T004", "a1"), ("T005", "a1")):
        conn.execute("UPDATE tasks SET current_attempt = ? WHERE task_id = ?", (a, t))
    page = workdeck_metrics.page(conn)
    assert CANARY not in page and "repo-" not in page
    samples = parse(page)
    assert samples[("tsw_tasks", (("status", "in_progress"), ("kind", "code")))] == 2
    assert samples[("tsw_tasks", (("status", "waiting_user"), ("kind", "design")))] == 1
    assert samples[("tsw_tasks", (("status", "done"), ("kind", "research")))] == 1
    # every state and kind is written, zero included
    assert sum(1 for k in samples if k[0] == "tsw_tasks") == len(STATES) * len(KINDS_ALLOWED)
    assert samples[("tsw_tasks", (("status", "ready"), ("kind", "code")))] == 0
    assert samples[("tsw_questions_open", ())] == 1
    assert samples[("tsw_follow_ups_open", ())] == 1
    assert samples[("tsw_workers", (("phase", "live"),))] == 1
    assert samples[("tsw_workers", (("phase", "standby"),))] == 1
    assert samples[("tsw_workers", (("phase", "starting"),))] == 1
    # two repositories have a task in progress or waiting on the user (T005 is accepted)
    assert samples[("tsw_repos_active", ())] == 2
    # every family has its TYPE line, as the text format asks
    for fam in workdeck_metrics.declaration()["families"]:
        assert f"# TYPE {fam} gauge" in page


@mark.use_case(UC)
def test_a_state_the_code_does_not_know_is_left_out(conn: sqlite3.Connection) -> None:
    task(conn, "T001", "some_new_state", "code", "r")
    page = workdeck_metrics.page(conn)
    assert "some_new_state" not in page
    assert sum(parse(page)[k] for k in parse(page) if k[0] == "tsw_tasks") == 0
