"""Usage metrics for an embedding portal from an in-memory projection (UC-DIRECT-016, DN018 §2a,
T427): the Prometheus page holds every declared family with counts only, every label value is one
the manifest declares, and no task title, repository name or question reaches it."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from math import prod
from typing import Any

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
        "tsw_tasks_oldest_age_seconds",
        "tsw_tasks_completed_total",
        "tsw_questions_answered_total",
        "tsw_questions_open_age_seconds",
        "tsw_follow_ups",
        "tsw_review_rounds_total",
        "tsw_review_findings",
        "tsw_review_budget_exhausted_total",
        "tsw_spares",
        "tsw_spares_idle_oldest_seconds",
        "tsw_attempts",
        "tsw_scheduler_lease",
        "tsw_input_handoffs_total",
        "tsw_session_messages_total",
        "tsw_session_messages_via_total",
    }
    assert fams["tsw_tasks_oldest_age_seconds"]["labels"] == {
        "status": [s for s in STATES if s not in ("accepted", "cancelled", "archived")]
    }
    # workdeck's rules for a declaration (its DN018 §3): names, at most 32 values, tokens only
    assert len(fams) < 32
    for name, fam in fams.items():
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) and not name.startswith("workdeck_")
        assert len(fam.get("labels", {})) <= 4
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
        kind = "counter" if fam.endswith("_total") else "gauge"
        assert f"# TYPE {fam} {kind}" in page


@mark.use_case(UC)
def test_a_state_the_code_does_not_know_is_left_out(conn: sqlite3.Connection) -> None:
    task(conn, "T001", "some_new_state", "code", "r")
    page = workdeck_metrics.page(conn)
    assert "some_new_state" not in page
    assert sum(parse(page)[k] for k in parse(page) if k[0] == "tsw_tasks") == 0


NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def family(
    samples: dict[tuple[str, tuple[tuple[str, str], ...]], int], name: str
) -> dict[Any, int]:
    """One family's samples keyed by their label values only."""
    return {
        tuple(v for _, v in labels) if len(labels) != 1 else labels[0][1]: value
        for (n, labels), value in samples.items()
        if n == name
    }


@mark.use_case(UC)
def test_every_declared_combination_is_written_and_the_page_stays_under_the_portals_limits(
    conn: sqlite3.Connection,
) -> None:
    fams = workdeck_metrics.declaration()["families"]
    page = workdeck_metrics.page(conn, now=NOW)
    samples = parse(page)
    # one series per combination of declared values, zero included, and nothing else
    expected = {
        name: prod(len(v) for v in fam.get("labels", {}).values()) for name, fam in fams.items()
    }
    for name, count in expected.items():
        assert sum(1 for k in samples if k[0] == name) == count, name
    for name, labels in samples:
        declared = fams[name].get("labels", {})
        assert [k for k, _ in labels] == list(declared)
        assert all(v in declared[k] for k, v in labels)
    # the portal keeps at most 200 series and 32 families of a plugin (workdeck DN018 §3)
    assert len(samples) == sum(expected.values()) < 200
    assert len(fams) < 32
    assert all(v == 0 for (n, _), v in samples.items() if n != "tsw_scheduler_lease")
    assert family(samples, "tsw_scheduler_lease") == {"held": 0, "expired": 0, "none": 1}


@mark.use_case(UC)
def test_ages_are_whole_seconds_from_now_skip_odd_times_and_are_never_negative(
    conn: sqlite3.Connection,
) -> None:
    for task_id, status, last_record, last_activity in (
        ("T001", "ready", "", "2026-12-10T11:00:00Z"),
        ("T002", "ready", "2026-12-10T10:00:00Z", "2026-12-10T11:59:00Z"),
        # an imported task's time that does not parse is left out
        ("T003", "done", "", f"yesterday {CANARY}"),
        # a time ahead of the clock is not a negative age
        ("T004", "in_progress", "2026-12-11T00:00:00Z", "t"),
        ("T005", "waiting_user", "2026-12-09T12:00:00.500+00:00", "t"),
        ("T006", "accepted", "", "2026-01-01T00:00:00Z"),
    ):
        task(conn, task_id, status, "code", "r")
        conn.execute(
            "UPDATE tasks SET last_record = ?, last_activity = ? WHERE task_id = ?",
            (last_record, last_activity, task_id),
        )
    conn.execute(
        "INSERT INTO input_requests(request_id, task_id, kind, status, question, binding) VALUES "
        "('Q-1', 'T001', 'in_session', 'pending', ?, '{}'), "
        "('Q-2', 'T001', 'in_session', 'resolved', ?, '{}')",
        (CANARY, CANARY),
    )
    conn.execute(
        "INSERT INTO in_session_requests(request_id, task_id, session_ref, asked_at, "
        "handoff_after, reserved) VALUES ('Q-1', 'T001', 's', '2026-12-10T11:55:00Z', 'x', 0), "
        "('Q-2', 'T001', 's', '2026-12-01T00:00:00Z', 'x', 0)"
    )
    for n, status, created in (
        (1, "available", "2026-12-10T11:30:00Z"),
        (2, "available", "2026-12-10T11:50:00Z"),
        (3, "starting", None),
        (4, "closed", "2026-11-01T00:00:00Z"),
        (5, "retire_failed", "2026-11-01T00:00:00Z"),
        (6, "some_new_status", None),
    ):
        conn.execute(
            "INSERT INTO spares(spare_id, number, session_name, workdir, title, prompt, status, "
            "requested_at, created_at) VALUES (?, ?, ?, 'w', ?, ?, ?, 't', ?)",
            (f"S{n}", n, CANARY, CANARY, CANARY, status, created),
        )
    page = workdeck_metrics.page(conn, now=NOW)
    assert CANARY not in page and "some_new_status" not in page
    samples = parse(page)
    ages = family(samples, "tsw_tasks_oldest_age_seconds")
    assert ages["ready"] == 7200
    assert ages["done"] == 0
    assert ages["in_progress"] == 0
    assert ages["waiting_user"] == 86399
    assert ages["intake"] == 0
    assert "accepted" not in ages and "archived" not in ages
    assert samples[("tsw_questions_open_age_seconds", ())] == 300
    spares = family(samples, "tsw_spares")
    assert spares == {
        "starting": 1,
        "available": 2,
        "not_created": 0,
        "claimed": 0,
        "lost": 0,
        "closed": 1,
        "retire_failed": 1,
    }
    assert samples[("tsw_spares_idle_oldest_seconds", ())] == 1800


@mark.use_case(UC)
def test_the_scheduler_lease_is_one_on_its_state(conn: sqlite3.Connection) -> None:
    def lease() -> dict[Any, int]:
        return family(parse(workdeck_metrics.page(conn, now=NOW)), "tsw_scheduler_lease")

    assert lease() == {"held": 0, "expired": 0, "none": 1}
    conn.execute(
        "INSERT INTO leases(name, holder_session, machine, acquired_at, expires_at, source_seq) "
        "VALUES ('scheduler', NULL, NULL, NULL, NULL, 1)"
    )
    assert lease() == {"held": 0, "expired": 0, "none": 1}
    conn.execute(
        "UPDATE leases SET holder_session = ?, machine = ?, expires_at = '2026-12-10T12:05:00Z'",
        (CANARY, CANARY),
    )
    assert lease() == {"held": 1, "expired": 0, "none": 0}
    conn.execute("UPDATE leases SET expires_at = '2026-12-10T12:00:00Z'")
    assert lease() == {"held": 0, "expired": 1, "none": 0}
    assert CANARY not in workdeck_metrics.page(conn, now=NOW)


@mark.use_case(UC)
def test_completions_answer_times_handoffs_and_follow_ups(conn: sqlite3.Connection) -> None:
    for task_id, status, kind, previous, accepted_at in (
        ("T001", "accepted", "code", "done", "2026-12-01T00:00:00Z"),
        # accepted, then archived: still accepted once
        ("T002", "archived", "code", "accepted", "2026-12-01T00:00:00Z"),
        ("T003", "cancelled", "design", "in_progress", None),
        ("T004", "archived", "design", "cancelled", None),
        ("T005", "in_progress", "research", None, None),
    ):
        task(conn, task_id, status, kind, "r")
        conn.execute(
            "UPDATE tasks SET previous_status = ?, accepted_at = ? WHERE task_id = ?",
            (previous, accepted_at, task_id),
        )
    asked = "2026-12-10T10:00:00Z"
    # (asked, first reply in the session, handed off, status, answered in the session)
    for n, (start, responded, handed_off, status, in_session) in enumerate(
        (
            (asked, "2026-12-10T10:01:00Z", None, "resolved", 1),
            (asked, "2026-12-10T10:05:00Z", "2026-12-10T10:02:00Z", "resolved", 1),  # 300 s: 5m
            (asked, "2026-12-10T10:05:01Z", None, "resolved", 1),
            (asked, "2026-12-10T11:00:00Z", None, "resolved", 1),
            (asked, "2026-12-10T20:00:00Z", "2026-12-10T10:30:00Z", "resolved", 1),
            (asked, "2026-12-12T10:00:00Z", None, "resolved", 1),
            (asked, "2026-12-10T09:00:00Z", None, "resolved", 1),  # before asked: unknown
            ("not a time", "2026-12-10T09:00:00Z", None, "resolved", 1),  # unknown
            (asked, None, None, "pending", 0),  # not answered
            # handed off and resolved elsewhere; a late reply in the session does not move it
            (asked, "2026-12-11T10:00:00Z", "2026-12-10T10:30:00Z", "resolved", 0),
            # resolved by the main session with no reply in the session at all
            (asked, None, "2026-12-10T10:30:00Z", "resolved", 0),
            # a reply that did not answer ("let me think"): still pending, not counted
            (asked, "2026-12-10T10:01:00Z", None, "pending", 0),
        )
    ):
        conn.execute(
            "INSERT INTO in_session_requests(request_id, task_id, session_ref, asked_at, "
            "handoff_after, reserved, responded_at, handed_off_at, answered_in_session) "
            "VALUES (?, 'T005', 's', ?, 'x', 0, ?, ?, ?)",
            (f"I-{n}", start, responded, handed_off, in_session),
        )
        conn.execute(
            "INSERT INTO input_requests(request_id, task_id, kind, status, question, binding) "
            "VALUES (?, 'T005', 'in_session', ?, ?, '{}')",
            (f"I-{n}", status, CANARY),
        )
    conn.execute(
        "INSERT INTO input_requests(request_id, task_id, kind, status, question, binding) VALUES "
        "('E-1', 'T005', 'escalation', 'resolved', ?, '{}'), "
        "('E-2', 'T005', 'escalation', 'resolved', ?, '{}'), "
        "('E-3', 'T005', 'escalation', 'pending', ?, '{}'), "
        "('E-4', 'T005', 'stale', 'resolved', ?, '{}')",
        (CANARY, CANARY, CANARY, CANARY),
    )
    for n, (status, kind, recorded) in enumerate(
        (
            ("open", "idea", "2026-12-09T12:00:00Z"),
            ("open", "idea", "2026-12-03T12:00:00Z"),  # exactly seven days: lt30d
            ("dismissed", "out_of_scope", "2026-11-11T12:00:00Z"),
            ("converted", "remaining", "2026-10-31T12:00:00Z"),
            ("open", "remaining", "t"),  # a time that does not parse is left out
            ("some_new_status", "idea", "2026-12-09T12:00:00Z"),
        )
    ):
        conn.execute(
            "INSERT INTO follow_ups(follow_up_id, task_id, revision, kind, title, detail, status, "
            "recorded_seq, recorded_at, recorded_by) VALUES (?, 'T005', 1, ?, ?, ?, ?, 1, ?, 'w')",
            (f"F-{n}", kind, CANARY, CANARY, status, recorded),
        )
    page = workdeck_metrics.page(conn, now=NOW)
    assert CANARY not in page and "some_new_status" not in page
    samples = parse(page)
    completed = family(samples, "tsw_tasks_completed_total")
    assert completed[("code", "accepted")] == 2
    assert completed[("design", "cancelled")] == 2
    assert completed[("code", "cancelled")] == 0
    assert completed[("research", "accepted")] == 0
    answered = family(samples, "tsw_questions_answered_total")
    assert {k[1]: v for k, v in answered.items() if k[0] == "in_session"} == {
        "5m": 2,
        "30m": 1,
        "2h": 1,
        "12h": 1,
        "longer": 1,
        "unknown": 4,
    }
    assert {k[1]: v for k, v in answered.items() if k[0] == "escalation"} == {
        "5m": 0,
        "30m": 0,
        "2h": 0,
        "12h": 0,
        "longer": 0,
        "unknown": 2,
    }
    assert samples[("tsw_input_handoffs_total", ())] == 4
    follow = family(samples, "tsw_follow_ups")
    assert follow[("open", "idea", "lt7d")] == 1
    assert follow[("open", "idea", "lt30d")] == 1
    assert follow[("dismissed", "out_of_scope", "lt30d")] == 1
    assert follow[("converted", "remaining", "older")] == 1
    assert sum(follow.values()) == 4


@mark.use_case(UC)
def test_reviews_attempts_and_session_messages(conn: sqlite3.Connection) -> None:
    task(conn, "T001", "in_progress", "code", "r")
    for n, (reviewer, verdict) in enumerate(
        (
            (f'{{"session": "codex-app-server", "model": "{CANARY}"}}', "pass"),
            ('{"session": "codex-app-server"}', "changes_requested"),
            ('{"session": "claude-headless", "model": "m"}', "changes_requested"),
            # a reviewer this code does not know, and one that is not JSON: other
            (f'{{"session": "{CANARY}"}}', "blocked"),
            (CANARY, "pass"),
            ('{"session": "copilot-cli"}', None),  # no verdict yet: not counted
            ('{"session": "copilot-cli"}', "some_new_verdict"),
        ),
        start=1,
    ):
        conn.execute(
            "INSERT INTO review_rounds(task_id, attempt, round, cycle, head, reviewer, verdict) "
            "VALUES ('T001', 'a1', ?, 1, 'h', ?, ?)",
            (n, reviewer, verdict),
        )
    for n, (severity, action, disposition) in enumerate(
        (
            ("high", "fix", None),
            ("high", "fix", None),
            ("medium", "reject", "overruled"),
            ("low", "defer", "deferred_approved"),
            ("critical", None, None),
            ("some_new_severity", "fix", None),
            ("info", "some_new_action", None),
        )
    ):
        conn.execute(
            "INSERT INTO findings(task_id, attempt, round, finding_id, cycle, severity, blocking, "
            "action, reason, disposition) VALUES ('T001', 'a1', 1, ?, 1, ?, 0, ?, ?, ?)",
            (f"f{n}", severity, action, CANARY, disposition),
        )
    for n, trigger in enumerate(
        ("review.budget_exhausted", "review.budget_exhausted", "worker.question")
    ):
        conn.execute(
            "INSERT INTO judgments(item_id, task_id, trigger, status, data) "
            "VALUES (?, 'T001', ?, 'open', ?)",
            (f"J-{n}", trigger, CANARY),
        )
    for n, (purpose, phase) in enumerate(
        (
            ("dispatch", "live"),
            ("dispatch", "live"),
            ("prestart", "standby"),
            (None, "planned"),
            ("something_else", "stopped"),
            ("dispatch", "some_new_phase"),
        )
    ):
        conn.execute(
            "INSERT INTO attempts(task_id, attempt, phase, purpose) VALUES ('T001', ?, ?, ?)",
            (f"a{n}", phase, purpose),
        )
    for n, via in enumerate(("workdeck", "workdeck", "dashboard", None, "teams")):
        conn.execute(
            "INSERT INTO session_messages(message_id, task_id, request_id, session_ref, text, "
            "sequence) VALUES (?, 'T001', 'Q', 's', ?, ?)",
            (f"m{n}", CANARY, n),
        )
        if via is not None:
            conn.execute(
                "INSERT INTO session_message_via(message_id, via, sequence) VALUES (?, ?, ?)",
                (f"m{n}", via, n),
            )
    page = workdeck_metrics.page(conn, now=NOW)
    assert CANARY not in page and "some_new_" not in page and '"m"' not in page
    samples = parse(page)
    rounds = family(samples, "tsw_review_rounds_total")
    assert rounds[("pass", "codex-app-server")] == 1
    assert rounds[("changes_requested", "codex-app-server")] == 1
    assert rounds[("changes_requested", "claude-headless")] == 1
    assert rounds[("blocked", "other")] == 1
    assert rounds[("pass", "other")] == 1
    assert sum(rounds.values()) == 5
    findings = family(samples, "tsw_review_findings")
    assert findings[("high", "fix")] == 2
    assert findings[("medium", "overruled")] == 1
    assert findings[("low", "deferred_approved")] == 1
    assert findings[("critical", "untriaged")] == 1
    assert sum(findings.values()) == 5
    assert samples[("tsw_review_budget_exhausted_total", ())] == 2
    attempts = family(samples, "tsw_attempts")
    assert attempts[("dispatch", "live")] == 2
    assert attempts[("prestart", "standby")] == 1
    assert attempts[("unknown", "planned")] == 1
    assert attempts[("unknown", "stopped")] == 1
    assert sum(attempts.values()) == 5
    # every message counts once; the way in counts where it was recorded (unknown ones left out)
    assert samples[("tsw_session_messages_total", ())] == 5
    assert family(samples, "tsw_session_messages_via_total") == {"workdeck": 2, "dashboard": 1}
    # recording the way in later moves nothing down: both are counters of facts that only grow
    conn.execute(
        "INSERT INTO session_message_via(message_id, via, sequence) VALUES ('m3', 'workdeck', 9)"
    )
    later = parse(workdeck_metrics.page(conn, now=NOW))
    assert later[("tsw_session_messages_total", ())] == 5
    assert family(later, "tsw_session_messages_via_total") == {"workdeck": 3, "dashboard": 1}
