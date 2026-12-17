"""Session labels for an embedding portal from an in-memory projection (UC-DIRECT-008, DN018
§2, T297). The expected labels are the ones workdeck's tsw annotator made from the same rows
(``readAnnotations`` in its ``src/annotators/tsw.ts``; the title is its ``detail`` as the portal
showed it, one ``key: value`` per line)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from tsw.errors import TswError
from tsw.host.session_labels import MAX_LABELS, MAX_TEXT, all_labels, answer, requested_ids
from tsw.projection import SCHEMA_SQL

mark = pytest.mark


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    yield db
    db.close()


def attempt(conn: sqlite3.Connection, task: str, name: str, phase: str, ref: str | None) -> None:
    conn.execute(
        "INSERT INTO attempts(task_id, attempt, phase, session_ref) VALUES (?, ?, ?, ?)",
        (task, name, phase, ref),
    )


def lease(conn: sqlite3.Connection, name: str, holder: str | None) -> None:
    conn.execute(
        "INSERT INTO leases(name, holder_session, source_seq) VALUES (?, ?, 1)", (name, holder)
    )


def routine(conn: sqlite3.Connection, generation: int, status: str, ref: str | None) -> None:
    conn.execute(
        "INSERT INTO routine_sessions(generation, session_name, workdir, status, session_ref, "
        "requested_at) VALUES (?, 'routine', 'w', ?, ?, 't')",
        (generation, status, ref),
    )


def worker(task: str, name: str, phase: str) -> dict[str, str]:
    return {
        "text": f"{task} · {name} · worker",
        "title": f"task: {task}\nattempt: {name}\nphase: {phase}\nrole: worker",
        "link": f"/tasks/{task}",
        "short": "w",
    }


ORCHESTRATOR = {
    "text": "orchestrator",
    "title": "role: orchestrator\nlease: scheduler",
    "link": "/",
    "short": "o",
}


@mark.use_case("UC-DIRECT-008")
def test_labels_match_the_annotator_by_role(conn: sqlite3.Connection) -> None:
    attempt(conn, "T001", "a1", "closed", "w-1")
    attempt(conn, "T001", "a2", "live", "w-2")
    attempt(conn, "T002", "a1", "starting", None)  # not bound yet: no session, no label
    attempt(conn, "T003", "a1", "standby", "orch")  # the orchestrator also works on T003
    lease(conn, "scheduler", "orch")
    lease(conn, "other", None)
    routine(conn, 1, "replaced", "r-1")
    routine(conn, 2, "bound", "r-2")
    routine(conn, 3, "requested", None)
    assert all_labels(conn) == {
        # A worker hangs under the lease holder in the portal (T369); the holder itself does not.
        "w-1": [{**worker("T001", "a1", "closed"), "parent": "orch"}],
        "w-2": [{**worker("T001", "a2", "live"), "parent": "orch"}],
        # Several labels on one session: workers first, then the orchestrator.
        "orch": [worker("T003", "a1", "standby"), ORCHESTRATOR],
        # A routine session works on no task: no link.
        "r-1": [routine_label(1, "replaced")],
        "r-2": [routine_label(2, "bound")],
    }


def routine_label(generation: int, phase: str) -> dict[str, str]:
    return {
        "text": f"routine g{generation}",
        "title": f"role: routine\ngeneration: {generation}\nphase: {phase}",
        "short": "r",
    }


def spare(conn: sqlite3.Connection, number: int, status: str, claimed_as: str | None) -> None:
    conn.execute(
        "INSERT INTO spares(spare_id, number, session_name, workdir, title, prompt, status, "
        "session_ref, requested_at, claimed_as) VALUES (?, ?, 'n', 'w', 't', 'p', ?, ?, 't', ?)",
        (f"S{number}", number, status, f"s-{number}", claimed_as),
    )


@mark.use_case("UC-DIRECT-008")
def test_every_kind_of_session_has_a_one_letter_short_form(conn: sqlite3.Connection) -> None:
    """The portal shows ``short`` as a circle in its session tree (T413, workdeck DN005 §10):
    w, o, r, s and c (T415). A spare claimed for a task is labelled as that attempt's worker."""
    attempt(conn, "T001", "a1", "live", "w-1")
    lease(conn, "scheduler", "orch")
    routine(conn, 1, "bound", "r-1")
    spare(conn, 1, "available", None)
    spare(conn, 2, "claimed", "chat")
    spare(conn, 3, "claimed", "task")
    labels = all_labels(conn)
    assert {sid: [x["short"] for x in got] for sid, got in labels.items()} == {
        "w-1": ["w"],
        "orch": ["o"],
        "r-1": ["r"],
        "s-1": ["s"],
        "s-2": ["c"],
    }
    assert labels["s-1"] == [
        {"text": "spare S1", "title": "role: spare\nspare: S1\nstate: available", "short": "s"}
    ]
    assert labels["s-2"] == [
        {"text": "chat S2", "title": "role: chat\nspare: S2\nstate: claimed", "short": "c"}
    ]
    # within the contract's limit (workdeck DN005 §10): one or two characters, no space or
    # control character, so the portal keeps it
    for got in labels.values():
        for label in got:
            short = label["short"]
            assert 1 <= len(short) <= 2 and short.isprintable() and not short.isspace()


@mark.use_case("UC-DIRECT-008")
def test_the_answer_has_every_session_asked_for_within_the_limits(
    conn: sqlite3.Connection,
) -> None:
    long_task = "T" + "9" * 400
    attempt(conn, long_task, "a1", "live", "w-long")
    attempt(conn, "T 1/x", "a1", "live", "w-odd")
    for n in range(MAX_LABELS + 5):
        attempt(conn, f"T{n:03}", "a1", "closed", "w-many")
    out = answer(conn, ["w-long", "nobody", "w-odd", "w-many"])["labels"]
    assert list(out) == ["w-long", "nobody", "w-odd", "w-many"]
    assert out["nobody"] == []
    text, title = out["w-long"][0]["text"], out["w-long"][0]["title"]
    assert len(text) == MAX_TEXT == len(title) and text.startswith(long_task[:100])
    assert out["w-odd"][0]["link"] == "/tasks/T%201%2Fx"  # one path segment, encoded
    assert len(out["w-many"]) == MAX_LABELS and out["w-many"][0]["text"] == "T000 · a1 · worker"


@mark.use_case("UC-DIRECT-008")
@pytest.mark.parametrize(
    ("body", "ids"),
    [
        ({"sessions": []}, []),
        ({"sessions": [{"id": "a"}, {"id": "b", "kind": "new"}], "since": 3}, ["a", "b"]),
        ({"sessions": [{"id": "a"}, {"id": "a"}]}, ["a"]),
        (
            {"sessions": [{"id": ""}, {"id": 7}, {}, "c", {"id": "x" * 513}, {"id": "x" * 512}]},
            ["x" * 512],
        ),
        # An unpaired surrogate names no session and could not be written back (PR #57 review).
        ({"sessions": [{"id": "\ud800"}, {"id": "a\udfff"}, {"id": "会话-✓"}]}, ["会话-✓"]),
    ],
)
def test_the_request_lists_session_ids(body: Any, ids: list[str]) -> None:
    assert requested_ids(body) == ids


@mark.use_case("UC-DIRECT-008")
@pytest.mark.parametrize("body", [None, [], {}, {"sessions": {"id": "a"}}, {"sessions": "a"}])
def test_a_request_without_a_session_list_is_refused(body: Any) -> None:
    with pytest.raises(TswError) as exc:
        requested_ids(body)
    assert exc.value.details["reason"] == "invalid_input"


@mark.use_case("UC-DIRECT-008")
@mark.use_case("UC-CODEX-001")
def test_a_codex_thread_is_answered_by_its_portal_id_with_its_parent(
    conn: sqlite3.Connection,
) -> None:
    """workdeck's Codex provider asks for ``codex:<thread>``; tsw recorded the bare one (T369)."""
    attempt(conn, "T001", "a1", "live", "thread-w")
    lease(conn, "scheduler", "thread-o")
    got = answer(conn, ["codex:thread-w", "codex:thread-o", "codex:unknown", "thread-w"])["labels"]
    assert got["codex:thread-w"] == [{**worker("T001", "a1", "live"), "parent": "thread-o"}]
    assert got["codex:thread-o"] == [ORCHESTRATOR]
    assert got["codex:unknown"] == []
    assert got["thread-w"] == got["codex:thread-w"]


@mark.use_case("UC-DIRECT-008")
def test_portal_ids_preserve_exact_matches_and_strip_only_one_known_prefix(
    conn: sqlite3.Connection,
) -> None:
    attempt(conn, "T001", "a1", "live", "w")
    lease(conn, "scheduler", "o")
    routine(conn, 1, "bound", "r")
    ids = ["copilot:w", "copilot:o", "copilot:r", "other:w", "copilot:codex:w"]
    assert answer(conn, ids)["labels"] == {
        "copilot:w": [{**worker("T001", "a1", "live"), "parent": "o"}],
        "copilot:o": [ORCHESTRATOR],
        "copilot:r": [routine_label(1, "bound")],
        "other:w": [],
        "copilot:codex:w": [],
    }
    routine(conn, 2, "bound", "copilot:w")
    assert answer(conn, ids)["labels"]["copilot:w"] == [routine_label(2, "bound")]


def parent_of(conn: sqlite3.Connection, session: str) -> str | None:
    return all_labels(conn)[session][0].get("parent")


@mark.use_case("UC-DIRECT-008")
@mark.use_case("UC-CODEX-001")
def test_a_worker_follows_the_lease_through_a_handover(conn: sqlite3.Connection) -> None:
    """A holds, A gives the lease up, B takes it: W hangs under A, A, then B (DN010 §4)."""
    attempt(conn, "T001", "a1", "live", "W")
    lease(conn, "scheduler", "A")
    assert parent_of(conn, "W") == "A"
    conn.execute("UPDATE leases SET holder_session = NULL WHERE name = 'scheduler'")
    conn.execute(
        "INSERT INTO lease_stood_down(session_id, via, stood_down_at, source_seq) "
        "VALUES ('A', 'release', 't', 5)"
    )
    assert parent_of(conn, "W") == "A"
    conn.execute("UPDATE leases SET holder_session = 'B' WHERE name = 'scheduler'")
    assert parent_of(conn, "W") == "B"


@mark.use_case("UC-DIRECT-008")
def test_without_any_holder_the_starter_is_the_parent(conn: sqlite3.Connection) -> None:
    attempt(conn, "T001", "a1", "live", "w-1")
    attempt(conn, "T002", "a1", "live", "w-2")
    conn.execute("UPDATE attempts SET controller = 'orch-0' WHERE task_id = 'T001'")
    conn.execute("UPDATE attempts SET controller = 'w-2' WHERE task_id = 'T002'")
    lease(conn, "scheduler", None)
    assert parent_of(conn, "w-1") == "orch-0"
    # never its own parent; nothing else known: no parent
    assert all_labels(conn)["w-2"] == [worker("T002", "a1", "live")]


@mark.use_case("UC-DIRECT-008")
def test_an_install_session_standing_down_is_nobodys_parent(conn: sqlite3.Connection) -> None:
    """``via: setup`` records an install session that never held the lease (T369 review r5)."""
    attempt(conn, "T001", "a1", "live", "W")
    conn.execute("UPDATE attempts SET controller = 'starter'")
    lease(conn, "scheduler", None)
    conn.execute(
        "INSERT INTO lease_stood_down(session_id, via, stood_down_at, source_seq) "
        "VALUES ('S', 'setup', 't', 9)"
    )
    assert parent_of(conn, "W") == "starter"
    conn.execute(
        "INSERT INTO lease_stood_down(session_id, via, stood_down_at, source_seq) "
        "VALUES ('A', 'release', 't', 5)"
    )
    assert parent_of(conn, "W") == "A"
