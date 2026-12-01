"""Who is calling (DN001 §7.1).

The app gives every session process its app session ID (``CLAUDE_CODE_HOST_SESSION_ID``), for
the MCP server and for hooks alike. A session bound to an attempt is that attempt's worker; a
session opened in the data directory is the orchestrator role; anything else may only ask who
it is. A session that was ever bound to an attempt keeps that binding: once the attempt is
replaced or closed the session is ``revoked`` (it may only ask who it is and read), and it never
falls back to the orchestrator role even if it is opened in the data directory. The session
bound to the newest routine generation is the routine session (DN006 §8.9); one bound to an older
generation is revoked. A session of the spare pool (DN002 §5.9) is ``spare`` until it is claimed:
claimed for a task it is that attempt's worker (its MCP server keeps the spare's folder as its
working directory after the session moves, so that folder counts as consistent); claimed as the
user's conversation it is an unrelated session. The working directory is a consistency check,
never the identity itself.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from tsw.home import Home, workdir_path
from tsw.machine.model import row_dict

SESSION_ENV = "CLAUDE_CODE_HOST_SESSION_ID"
# Hosts that name the calling session in every MCP call instead of in the server's environment
# (T369 prototype, CX001 §5): the Codex app-server puts the thread in each ``tools/call``'s
# ``_meta`` and starts MCP servers without it. Set ``TSW_HOST`` to one of these in the MCP
# registration; without it the server keeps reading ``SESSION_ENV`` only.
HOST_ENV = "TSW_HOST"
META_HOSTS = frozenset({"codex"})
WORKER_PHASES = frozenset({"live", "standby", "stopped"})
# The only ``tsw`` commands a host session may run on the command line; everything that writes
# the ledger goes through the MCP server, where the caller is the session itself (DN001 §7.1).
HOST_CLI_COMMANDS = frozenset(
    {
        "mcp",
        "guard",
        "review run",
        "home",
        "config show",
        "config validate",
        "tool list",
        "host install-hint",
        "host update-plan",
        "dashboard status",
        # Prints the Dashboard's workdeck manifest (T309); its ``--out`` is refused in a session.
        "dashboard workdeck-manifest",
        "lease show",
        "ledger audit",
        # The install script's read-only commands run in any session (DN009 §8, CC008 §5.8).
        "setup check",
        "setup plan",
        "setup verify",
        # The model lists (DN004 §3.4): read-only; the session entry asks the install's model
        # questions with ``setup models``. ``reviewer set`` is the user's own (DN006 §8.10).
        "setup models",
        "reviewer models",
        # The reviewers' unarchived Codex threads (T372, DN004 §3.5): listing only reads; its
        # ``--archive`` is refused by the command itself in every session (T379: the user's own),
        # and by the hook too: a Codex shell has no Claude marker for the command to see (T371).
        "review threads",
    }
)
# The main session updates itself (T282, CC008 §5.7): inside a session only the orchestrator role
# may run these on the command line, once the user confirmed in the conversation (the orchestrate
# skill asks; tsw cannot tell a confirmation from other words). Every other session, including
# one opened outside the data directory, is refused.
# ``dashboard restart`` (T283): the OS restarts the user's installed service, which reads its own
# token; the session never sees it (DN006 §8.10).
MAIN_SESSION_CLI_COMMANDS = frozenset({"host render", "dashboard restart"})
# The install script (DN009 §8, CC008 §5.8, T305): a terminal, a session bound to no data
# directory (the first install has none: tsw resolves it as an unrelated session) and the main
# session (upgrade, repair, uninstall) may run these, including the Dashboard registration and the
# render inside them; a worker, the routine session, a revoked or a pending session may not.
SETUP_CLI_COMMANDS = frozenset({"setup install", "setup uninstall"})


# Under the data directory's cache/: one empty file per session whose SessionStart hook ran, so
# ``whoami`` can tell whether the host runs tsw's hooks for it (CX006 §3.3).
HOOKS_SEEN = "hooks-seen"


def hooks_seen_path(home: Home, session_id: str) -> Path:
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in session_id)
    return home.cache_dir / HOOKS_SEEN / name


def _norm(path: Path) -> str:
    return os.path.normcase(str(path.expanduser().resolve()))


def within(path: Path, root: Path) -> bool:
    target, base = _norm(path), _norm(root)
    return target == base or target.startswith(base.rstrip("\\/") + os.sep)


@dataclass(frozen=True)
class Identity:
    role: str  # orchestrator | worker | routine | spare | revoked | none
    session_id: str | None
    cwd: Path
    task_id: str | None = None
    attempt: str | None = None
    phase: str | None = None
    brief_path: str | None = None
    brief_revision: int | None = None
    writable_roots: tuple[Path, ...] = field(default_factory=tuple)
    cwd_consistent: bool = True
    pending: bool = False  # not bound yet, but started in a starting attempt's directory
    pending_role: str | None = None  # the role a pending session is about to get
    spare_id: str | None = None  # the spare session this was (DN002 §5.9)
    claimed_as: str | None = None  # task | chat, once claimed

    def to_dict(self) -> dict[str, object]:
        return {
            "role": self.role,
            "session_id": self.session_id,
            "cwd": str(self.cwd),
            "task_id": self.task_id,
            "attempt": self.attempt,
            "phase": self.phase,
            "brief_path": self.brief_path,
            "brief_revision": self.brief_revision,
            "writable_roots": [str(p) for p in self.writable_roots],
            "cwd_consistent": self.cwd_consistent,
            "pending": self.pending,
            **({"pending_role": self.pending_role} if self.pending_role else {}),
            **({"spare_id": self.spare_id} if self.spare_id else {}),
            **({"claimed_as": self.claimed_as} if self.claimed_as else {}),
        }


def resolve(conn: sqlite3.Connection, home: Home, env: Mapping[str, str], cwd: Path) -> Identity:
    session = env.get(SESSION_ENV) or None
    if session:
        row = row_dict(
            conn.execute(
                "SELECT * FROM attempts WHERE session_ref = ? ORDER BY rowid DESC LIMIT 1",
                (session,),
            ).fetchone()
        )
        if row is not None and row["phase"] not in WORKER_PHASES:
            return Identity(
                role="revoked",
                session_id=session,
                cwd=cwd,
                task_id=str(row["task_id"]),
                attempt=str(row["attempt"]),
                phase=str(row["phase"]),
                cwd_consistent=False,
            )
        if row is not None:
            roots = [home.root / "work" / str(row["task_id"]) / str(row["attempt"])]
            if row["workdir"]:
                roots.insert(0, workdir_path(home, str(row["workdir"])))
            # A worker claimed from the spare pool starts in the spare's folder and its MCP
            # server stays there after the session moves (T363 probes): consistent, not writable.
            spare = _spare_of(conn, session)
            places = [*roots]
            if spare is not None and spare["claimed_as"] == "task":
                places.append(home.root / str(spare["workdir"]))
            consistent = any(within(cwd, root) for root in places)
            return Identity(
                role="worker",
                session_id=session,
                cwd=cwd,
                task_id=str(row["task_id"]),
                attempt=str(row["attempt"]),
                phase=str(row["phase"]),
                brief_path=row["brief_path"],
                brief_revision=row["brief_revision"],
                writable_roots=tuple(roots),
                cwd_consistent=consistent,
                spare_id=str(spare["spare_id"]) if spare is not None else None,
                claimed_as="task" if spare is not None else None,
            )
    if session:
        routine = row_dict(
            conn.execute(
                "SELECT * FROM routine_sessions WHERE session_ref = ? "
                "ORDER BY generation DESC LIMIT 1",
                (session,),
            ).fetchone()
        )
        if routine is not None:
            gen = f"routine-g{routine['generation']}"
            if routine["status"] != "bound":
                return Identity(
                    role="revoked",
                    session_id=session,
                    cwd=cwd,
                    attempt=gen,
                    phase=str(routine["status"]),
                    cwd_consistent=False,
                )
            return Identity(
                role="routine",
                session_id=session,
                cwd=cwd,
                attempt=gen,
                phase="live",
                cwd_consistent=within(cwd, home.root / str(routine["workdir"])),
            )
    spare = _spare_of(conn, session) if session else None
    if spare is not None:
        if spare["status"] == "available":
            return Identity(
                role="spare",
                session_id=session,
                cwd=cwd,
                attempt=str(spare["spare_id"]),
                phase="available",
                spare_id=str(spare["spare_id"]),
            )
        # Claimed as the user's conversation, or out of the pool: an unrelated session.
        return Identity(
            role="none",
            session_id=session,
            cwd=cwd,
            phase=str(spare["status"]),
            spare_id=str(spare["spare_id"]),
            claimed_as=spare["claimed_as"],
        )
    if session and _norm(cwd) == _norm(home.root):
        return Identity(role="orchestrator", session_id=session, cwd=cwd)
    starting = _awaiting_routine(conn, home, cwd) if session else None
    if starting is not None:
        return Identity(
            role="none",
            session_id=session,
            cwd=cwd,
            attempt=f"routine-g{starting['generation']}",
            phase="starting",
            pending=True,
            pending_role="routine",
        )
    making = _awaiting_spare(conn, home, cwd) if session else None
    if making is not None:
        return Identity(
            role="none",
            session_id=session,
            cwd=cwd,
            attempt=str(making["spare_id"]),
            phase="starting",
            pending=True,
            pending_role="spare",
            spare_id=str(making["spare_id"]),
        )
    pending = _awaiting_session(conn, home, cwd) if session else None
    if pending is not None:
        return Identity(
            role="none",
            session_id=session,
            cwd=cwd,
            task_id=str(pending["task_id"]),
            attempt=str(pending["attempt"]),
            phase=str(pending["phase"]),
            pending=True,
            pending_role="worker",
        )
    return Identity(role="none", session_id=session, cwd=cwd)


def session_from_meta(env: Mapping[str, str], meta: Any) -> str | None:
    """The calling session a host names in an MCP call's ``_meta`` (T369, CX001 §5).

    Only for a server registered with ``TSW_HOST=codex``: Codex puts the thread id in
    ``_meta.threadId`` (and in ``x-codex-turn-metadata.thread_id``) of every ``tools/call``. The
    host writes ``_meta``, not the model, so it is as trustworthy as the environment variable is for
    Claude Code. A ``SESSION_ENV`` such a server inherits (Codex started from inside a Claude
    session passes it on) names that other session, not the caller, so the call's thread wins
    (T371, CX001 §5). Anything else yields ``None``.
    """
    if env.get(HOST_ENV) not in META_HOSTS or not isinstance(meta, dict):
        return None
    fields = cast("dict[str, Any]", meta)
    candidates: list[Any] = [fields.get("threadId")]
    turn: Any = fields.get("x-codex-turn-metadata")
    if isinstance(turn, dict):
        candidates.append(cast("dict[str, Any]", turn).get("thread_id"))
    for value in candidates:
        if isinstance(value, str) and value.strip() and len(value) <= 128:
            return value.strip()
    return None


def listing_identity(conn: sqlite3.Connection, home: Home, cwd: Path) -> Identity:
    """Who a meta-host session most likely is, for ``tools/list`` only (T369, CX001 §5).

    Codex lists an MCP server's tools when the thread starts, before any call names the thread,
    so the list follows the place: the data directory lists the orchestrator's tools, an
    attempt's directory (starting or bound) the worker's, the routine folder the routine
    session's. Calls never use this: each call is resolved from the session in its ``_meta``.
    """
    if _norm(cwd) == _norm(home.root):
        return Identity(role="orchestrator", session_id=None, cwd=cwd)
    for row in conn.execute(
        "SELECT * FROM attempts WHERE phase IN ('starting', 'live', 'standby', 'stopped') "
        "AND generation_valid = 1 ORDER BY rowid DESC"
    ):
        found = row_dict(row)
        assert found is not None
        roots = [home.root / "work" / str(found["task_id"]) / str(found["attempt"])]
        if found["workdir"]:
            roots.append(workdir_path(home, str(found["workdir"])))
        if any(within(cwd, root) for root in roots):
            return Identity(
                role="none",
                session_id=None,
                cwd=cwd,
                task_id=str(found["task_id"]),
                attempt=str(found["attempt"]),
                phase=str(found["phase"]),
                pending=True,
                pending_role="worker",
            )
    routine = row_dict(
        conn.execute("SELECT * FROM routine_sessions ORDER BY generation DESC LIMIT 1").fetchone()
    )
    if routine is not None and within(cwd, home.root / str(routine["workdir"])):
        return Identity(role="none", session_id=None, cwd=cwd, pending=True, pending_role="routine")
    return Identity(role="none", session_id=None, cwd=cwd)


def _spare_of(conn: sqlite3.Connection, session: str) -> dict[str, Any] | None:
    """The spare-pool record of this session (DN002 §5.9), if it was one."""
    try:
        found = conn.execute(
            "SELECT * FROM spares WHERE session_ref = ? ORDER BY number DESC LIMIT 1", (session,)
        ).fetchone()
    except sqlite3.OperationalError:  # a projection from before the pool
        return None
    return row_dict(found)


def _awaiting_spare(conn: sqlite3.Connection, home: Home, cwd: Path) -> dict[str, Any] | None:
    """The spare session being created in ``cwd`` (its own folder under ``spares/``)."""
    try:
        rows = conn.execute(
            "SELECT * FROM spares WHERE status = 'starting' AND session_ref IS NULL"
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    for row in rows:
        found = row_dict(row)
        if found is not None and within(cwd, home.root / str(found["workdir"])):
            return found
    return None


def _awaiting_routine(conn: sqlite3.Connection, home: Home, cwd: Path) -> dict[str, Any] | None:
    """The routine generation being created in ``cwd`` (the data directory's ``routine/``)."""
    row = row_dict(
        conn.execute("SELECT * FROM routine_sessions ORDER BY generation DESC LIMIT 1").fetchone()
    )
    if row is None or row["status"] != "starting" or row["session_ref"] is not None:
        return None
    return row if within(cwd, home.root / str(row["workdir"])) else None


def _awaiting_session(conn: sqlite3.Connection, home: Home, cwd: Path) -> dict[str, Any] | None:
    """The attempt whose session is being created in ``cwd``, if any.

    The orchestrator records the attempt (``starting``), creates the session in the attempt's
    directory and binds it only after the app has returned the session ID. The new session's
    MCP server lists its tools in between, and hosts may keep that first list, so such a
    session is listed as the worker it is about to become; every call still waits for the
    binding.
    """
    for row in conn.execute(
        "SELECT * FROM attempts WHERE phase = 'starting' AND generation_valid = 1 "
        "AND session_ref IS NULL ORDER BY rowid DESC"
    ):
        found = row_dict(row)
        assert found is not None
        roots = [home.root / "work" / str(found["task_id"]) / str(found["attempt"])]
        if found["workdir"]:
            roots.append(workdir_path(home, str(found["workdir"])))
        if any(within(cwd, root) for root in roots):
            return found
    return None
