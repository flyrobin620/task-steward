"""Session labels for an embedding portal: ``POST /workdeck/labels`` (DN018 §2, T297).

The contract is the embedding portal's (workdeck DN005 §10, decision 0023): the portal asks for
the sessions it lists, ``{"sessions": [{"id": "<session id>"}, ...]}``, and shows the plain-text
labels the plugin answers,
``{"labels": {"<session id>": [{"text", "title", "link", "short"}]}}``. The labels are the ones
workdeck's in-process tsw annotator made from this data directory's projection
(``readAnnotations`` in its ``src/annotators/tsw.ts``), which the endpoint replaces:

=============================  =========================  ===================  =========
session                        text                       link                 short
=============================  =========================  ===================  =========
``attempts.session_ref``       ``<task> · <attempt> ·     ``/tasks/<task>``    ``w``
                               worker``
``leases.holder_session``      ``orchestrator``           ``/`` (the board)    ``o``
``routine_sessions.session_    ``routine g<generation>``  none                 ``r``
ref``
``spares.session_ref``         ``spare S<n>`` (waiting)   none                 ``s`` / ``c``
                               or ``chat S<n>``
=============================  =========================  ===================  =========

``short`` is the label's short form, one letter for the kind of session, which the portal shows
as a circle in its session tree in place of the text, the circle opening the link (T413, workdeck
DN005 §10; T415). Every kind carries one, so a tree of tsw sessions reads the same way; the whole
label stays on hover. Portals from before it ignore the field (the contract only grows).

A worker's label also names its ``parent``: the session the portal hangs it under when the host
records no parent (Codex threads are peers; T369 POC, CX018 §1, DN013 §5). It is the session
holding the scheduling lease, the orchestrator that controls the attempt (DN010 §4); with no
holder, the session that last gave the lease up (``lease_stood_down``); when nobody ever held it,
the orchestrator that started the attempt (``attempts.controller``). A worker is never its own
parent. An id the portal prefixes
with its provider (``codex:<thread>``) is answered for the bare id tsw recorded.

The spare pool's sessions (DN038, T363) are labelled while they wait and once the user
claimed one as a conversation; one claimed for a task is labelled as that attempt's worker.

``title`` is what the portal showed as the annotator label's tooltip: its ``detail``, one
``key: value`` per line. Reading is all this does; nothing is written to the ledger.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any, cast

from tsw.errors import rejected
from tsw.host.status import task_href

LABELS_PATH = "/workdeck/labels"
# The contract's limits (workdeck DN005 §10).
MAX_LABELS = 64
MAX_TEXT = 256
MAX_ID = 512
# A full refresh lists every session the portal shows; ids are short, so this is generous.
MAX_LABELS_BODY = 1 << 20

Label = dict[str, str]


def requested_ids(body: Any) -> list[str]:
    """The session ids asked for, in order and without repeats.

    Unknown fields are ignored (the contract only grows); an entry whose ``id`` is not a string of
    1-512 characters of text (no unpaired surrogate) is skipped. A body that is not an object
    with a ``sessions`` array is refused, so the portal keeps the labels it had.
    """
    fields = cast("dict[str, Any]", body) if isinstance(body, dict) else {}
    sessions: Any = fields.get("sessions")
    if not isinstance(sessions, list):
        raise rejected("请求体应为带 sessions 数组的 JSON 对象", reason="invalid_input")
    out: dict[str, None] = {}
    for entry in cast("list[Any]", sessions):
        found: Any = cast("dict[str, Any]", entry).get("id") if isinstance(entry, dict) else None
        if isinstance(found, str) and 0 < len(found) <= MAX_ID and _text(found):
            out[found] = None
    return list(out)


def _text(value: str) -> bool:
    """Whether ``value`` is text UTF-8 can carry: JSON lets an unpaired surrogate (``"\\ud800"``)
    through, which names no session and could not be written back (PR #57 review)."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _title(detail: Iterable[tuple[str, Any]]) -> str:
    return "\n".join(f"{key}: {value}" for key, value in detail)


def _label(text: str, title: str, link: str | None, short: str) -> Label:
    out = {"text": text[:MAX_TEXT], "title": title[:MAX_TEXT]}
    if link is not None:
        out["link"] = link
    out["short"] = short
    return out


def all_labels(conn: sqlite3.Connection) -> dict[str, list[Label]]:
    """Every session's labels by host session id: workers, then orchestrators, then routines."""
    out: dict[str, list[Label]] = {}

    def add(session: Any, label: Label) -> None:
        if session:
            out.setdefault(str(session), []).append(label)

    controllers = _controllers(conn)
    for row in conn.execute(
        "SELECT task_id, attempt, phase, session_ref, controller FROM attempts "
        "WHERE session_ref IS NOT NULL ORDER BY rowid"
    ):
        task, attempt = str(row["task_id"]), str(row["attempt"])
        detail = (("task", task), ("attempt", attempt), ("phase", row["phase"]), ("role", "worker"))
        label = _label(f"{task} · {attempt} · worker", _title(detail), "/" + task_href(task), "w")
        candidates = [*controllers, row["controller"]]
        parent = next((str(c) for c in candidates if c and str(c) != str(row["session_ref"])), None)
        if parent is not None:
            label["parent"] = parent
        add(row["session_ref"], label)
    for row in conn.execute(
        "SELECT name, holder_session FROM leases WHERE holder_session IS NOT NULL ORDER BY rowid"
    ):
        detail = (("role", "orchestrator"), ("lease", row["name"]))
        add(row["holder_session"], _label("orchestrator", _title(detail), "/", "o"))
    for row in conn.execute(
        "SELECT generation, status, session_ref FROM routine_sessions "
        "WHERE session_ref IS NOT NULL ORDER BY generation"
    ):
        generation = row["generation"]
        detail = (("role", "routine"), ("generation", generation), ("phase", row["status"]))
        add(row["session_ref"], _label(f"routine g{generation}", _title(detail), None, "r"))
    for row in conn.execute(
        "SELECT spare_id, status, claimed_as, session_ref FROM spares "
        "WHERE session_ref IS NOT NULL AND (status = 'available' OR claimed_as = 'chat') "
        "ORDER BY number"
    ):
        sid = str(row["spare_id"])
        kind = "chat" if row["claimed_as"] == "chat" else "spare"
        detail = (("role", kind), ("spare", sid), ("state", row["status"]))
        add(row["session_ref"], _label(f"{kind} {sid}", _title(detail), None, kind[0]))
    return out


def _controllers(conn: sqlite3.Connection) -> list[str]:
    """Who controls the attempts now, in order of preference (DN010 §4): the lease holder, else
    the session that last gave the lease up. Empty when nobody ever held it."""
    held = [
        str(r["holder_session"])
        for r in conn.execute(
            "SELECT holder_session FROM leases WHERE holder_session IS NOT NULL ORDER BY rowid"
        )
    ]
    try:
        last = conn.execute(
            # only sessions that gave the lease up: ``setup`` marks install sessions that never
            # held it (tsw/setup/steps.py), which are nobody's orchestrator
            "SELECT session_id FROM lease_stood_down WHERE via IN ('release', 'takeover') "
            "ORDER BY source_seq DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:  # a projection from before the table
        last = None
    return [*held, *([str(last["session_id"])] if last else [])]


def answer(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, Any]:
    """The contract's answer: every session asked for, an empty list when it has no label."""
    found: Mapping[str, list[Label]] = all_labels(conn)
    return {"labels": {sid: list(_of(found, sid))[:MAX_LABELS] for sid in ids}}


# Portal ids that carry their provider in front of the host's own id (T369 POC: workdeck's Codex
# provider lists ``codex:<thread>``; tsw records the bare thread id).
PROVIDER_PREFIXES = ("codex:",)


def _of(found: Mapping[str, list[Label]], sid: str) -> list[Label]:
    if sid in found:
        return found[sid]
    for prefix in PROVIDER_PREFIXES:
        if sid.startswith(prefix):
            return found.get(sid[len(prefix) :], [])
    return []
