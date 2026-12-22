"""Who is calling (DN011 §1).

The app gives every session process its app session ID (``CLAUDE_CODE_HOST_SESSION_ID``), for
the MCP server and for hooks alike. A session bound to an attempt is that attempt's worker; a
session opened in the data directory is the orchestrator role; anything else may only ask who
it is. A session that was ever bound to an attempt keeps that binding: once the attempt is
replaced or closed the session is ``revoked`` (it may only ask who it is and read), and it never
falls back to the orchestrator role even if it is opened in the data directory. The session
bound to the newest routine generation is the routine session (DN019); one bound to an older
generation is revoked. A session of the spare pool (DN038) is ``spare`` until it is claimed:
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
from typing import Any

from tsw.home import Home, workdir_path
from tsw.machine.model import row_dict
from tsw.plugins import registry
from tsw.plugins.api import CallIdentity

SESSION_ENV = "CLAUDE_CODE_HOST_SESSION_ID"
# Hosts that name the calling session in every MCP call instead of in the server's environment
# (T369 prototype, CX011; DN049 §3.3): the Codex app-server puts the thread in each
# ``tools/call``'s ``_meta`` and starts MCP servers without it. Set ``TSW_HOST`` to one of these
# in the MCP registration; without it the server keeps reading ``SESSION_ENV`` only. Which values
# there are, and how each reads ``_meta``, is the host plugins' (``tsw.plugins.registry``).
HOST_ENV = "TSW_HOST"


def meta_hosts() -> frozenset[str]:
    """The ``TSW_HOST`` values a plugin reads the calling session for."""
    return frozenset(registry.identity_readers())


WORKER_PHASES = frozenset({"live", "standby", "stopped"})
# The only ``tsw`` commands a host session may run on the command line; everything that writes
# the ledger goes through the MCP server, where the caller is the session itself (DN011 §1).
HOST_CLI_COMMANDS = frozenset(
    {
        "mcp",
        "guard",
        "review run",
        "review status",
        "home",
        "config show",
        "config validate",
        "tool list",
        "host install-hint",
        "host update-plan",
        # The release notes and the new-version check (DN030 §3, T400): read-only (the check
        # only fetches); the main session's MCP server runs the check as a child process.
        "host release-notes",
        "host update-check",
        "dashboard status",
        # Prints the Dashboard's workdeck manifest (T309); its ``--out`` is refused in a session.
        "dashboard workdeck-manifest",
        "lease show",
        "ledger audit",
        # The install script's read-only commands run in any session (DN009 §8, CC008 §5.7).
        "setup check",
        "setup plan",
        "setup verify",
        # The model lists (DN041): read-only; the session entry asks the install's model
        # questions with ``setup models``. ``reviewer set`` is the user's own (DN021).
        "setup models",
        "reviewer models",
        # The reviewers' unarchived Codex threads (T372, DN042): listing only reads; its
        # ``--archive`` is refused by the command itself in every session (T379: the user's own).
        "review threads",
    }
)
# The main session updates itself (T282, CC030 §2): inside a session only the orchestrator role
# may run these on the command line, once the user confirmed in the conversation (the
# tsw-orchestrate skill asks; tsw cannot tell a confirmation from other words). Every other
# one opened outside the data directory, is refused.
# ``dashboard restart`` (T283): the OS restarts the user's installed service, which reads its own
# token; the session never sees it (DN022 §1).
MAIN_SESSION_CLI_COMMANDS = frozenset({"host render", "dashboard restart", "review guidance"})
# The install script (DN009 §8, CC008 §5.7, T305): a terminal, a session bound to no data
# directory (the first install has none: tsw resolves it as an unrelated session) and the main
# session (upgrade, repair, uninstall) may run these, including the Dashboard registration and the
# render inside them; a worker, the routine session, a revoked or a pending session may not.
SETUP_CLI_COMMANDS = frozenset({"setup install", "setup uninstall"})


# Windows extended-length prefixes (``\\?\C:\...``, ``\\?\UNC\server\share\...``), with either
# slash: a host may put them on paths (CP001 §3.3 item 3), and ``resolve()`` may return them for
# a path behind a link.
_UNC_PREFIXES = ("\\\\?\\UNC\\", "//?/UNC/")
_LONG_PREFIXES = ("\\\\?\\", "//?/")


def strip_win_extended_prefix(raw: str) -> str:
    r"""``raw`` without a Windows extended-length prefix: ``\\?\UNC\server\share`` becomes
    ``\\server\share`` and ``\\?\C:\x`` becomes ``C:\x``; anything else is unchanged."""
    for prefix in _UNC_PREFIXES:
        if raw[: len(prefix)].upper() == prefix.upper():
            return prefix[0] * 2 + raw[len(prefix) :]
    for prefix in _LONG_PREFIXES:
        if raw.startswith(prefix):
            return raw[len(prefix) :]
    return raw


def resolve_path(path: Path) -> Path:
    """``path`` made absolute with links followed, without an extended-length prefix before or
    after resolving: path arithmetic and a file-system lookup only, never the ledger."""
    clean = Path(strip_win_extended_prefix(str(path))).expanduser()
    try:
        resolved = clean.resolve()
    except (OSError, RuntimeError, ValueError):  # a link loop or a malformed path
        resolved = clean.absolute()
    return Path(strip_win_extended_prefix(str(resolved)))


def _norm(path: Path) -> str:
    return os.path.normcase(str(resolve_path(path)))


def same_path(a: Path, b: Path) -> bool:
    """Whether ``a`` and ``b`` name the same file or directory (links followed, case aside)."""
    return _norm(a) == _norm(b)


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
    spare_id: str | None = None  # the spare session this was (DN038)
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
            # A worktree the host made for the session, wherever it is (DN049 §3.2).
            roots[:0] = adopted_worktrees(conn, str(row["task_id"]), str(row["attempt"]))
            # A worker claimed from the spare pool starts in the spare's folder and its MCP
            # server stays there after the session moves (T363 probes): consistent, not writable.
            spare = _spare_of(conn, session)
            places = [*roots]
            if spare is not None and spare["claimed_as"] == "task":
                places.append(home.root / str(spare["workdir"]))
            consistent = any(within(cwd, root) for root in places) or (
                # A host that starts sessions only in its own projects starts a worker without a
                # repository in the data directory itself (DN049 §3.2 item 6).
                in_home_session(row["adapter"]) and _norm(cwd) == _norm(home.root)
            )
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
                cwd_consistent=within(cwd, home.root / str(routine["workdir"]))
                # A host that starts sessions only in its own projects runs it in the data
                # directory; its start carried a binding mark (DN049 §3.2 item 6, §3.3).
                or (
                    _norm(cwd) == _norm(home.root)
                    and _routine_marked(conn, int(routine["generation"]))
                ),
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
    # A session that named its binding mark before the main session registered it (DN049
    # §3.3): pending for that attempt or routine generation, even in the data directory.
    bound = _named_binding(conn, session) if session else None
    if bound is not None and not bound["live"]:
        # Its attempt or generation went on without it: it may only ask who it is.
        routine_gen = f"routine-g{bound['generation']}" if bound["kind"] == "routine" else None
        return Identity(
            role="revoked",
            session_id=session,
            cwd=cwd,
            task_id=None if routine_gen else str(bound["task_id"]),
            attempt=routine_gen or str(bound["attempt"]),
            phase=str(bound["phase"]),
            cwd_consistent=False,
        )
    if bound is not None:
        if bound["kind"] == "routine":
            return Identity(
                role="none",
                session_id=session,
                cwd=cwd,
                attempt=f"routine-g{bound['generation']}",
                phase="starting",
                pending=True,
                pending_role="routine",
            )
        return Identity(
            role="none",
            session_id=session,
            cwd=cwd,
            task_id=str(bound["task_id"]),
            attempt=str(bound["attempt"]),
            phase=str(bound["phase"]),
            pending=True,
            pending_role="worker",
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


def call_identity(env: Mapping[str, str], meta: Any) -> CallIdentity | None:
    """The calling session a host names for one MCP call (T369, CX011; DN049 §3.3).

    Only for a server registered with ``TSW_HOST=<host>`` and started without ``SESSION_ENV``:
    the plugin of that host reads the call's ``_meta`` (Codex: ``threadId``). The host writes
    ``_meta``, not the model, so it is as trustworthy as the environment variable is for Claude
    Code. Anything else yields ``None``.
    """
    if env.get(SESSION_ENV):
        return None
    reader = registry.identity_readers().get(str(env.get(HOST_ENV) or ""))
    return None if reader is None else reader(env, meta)


def env_identity(env: Mapping[str, str]) -> CallIdentity | None:
    """The session a process's environment names: a host plugin's reading of it (DN049
    §3.3). With ``TSW_HOST`` (an MCP registration) that host's; without it (a session's shell,
    where only the host's own variables are set) every registered reader's, first match.
    Claude Code's sessions name it in ``SESSION_ENV``, read by :func:`resolve` itself."""
    if env.get(SESSION_ENV):
        return None
    if env.get(HOST_ENV):
        return call_identity(env, None)
    for reader in registry.identity_readers().values():
        found = reader(env, None)
        if found is not None:
            return found
    return None


def session_from_meta(env: Mapping[str, str], meta: Any) -> str | None:
    """The session :func:`call_identity` names, or None."""
    found = call_identity(env, meta)
    return None if found is None else found.session_id


def listing_identity(conn: sqlite3.Connection, home: Home, cwd: Path) -> Identity:
    """Who a meta-host session most likely is, for ``tools/list`` only (T369, CX011).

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
        roots.extend(adopted_worktrees(conn, str(found["task_id"]), str(found["attempt"])))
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


def adopted_worktrees(conn: sqlite3.Connection, task_id: str, attempt: str) -> list[Path]:
    """The worktrees a host made for this attempt's session and tsw registered (DN049 §3.2)."""
    try:
        rows = conn.execute(
            "SELECT path FROM adopted_worktrees WHERE task_id = ? AND attempt = ? ORDER BY repo",
            (task_id, attempt),
        ).fetchall()
    except sqlite3.OperationalError:  # a projection from before adopted worktrees
        return []
    return [Path(str(r["path"])) for r in rows]


def in_home_session(adapter: Any) -> bool:
    """Whether the adapter starts sessions without a directory of tsw's choosing: a session
    without a repository runs in the data directory itself (DN049 §3.2 item 6)."""
    from tsw.plugins.catalog import SESSIONS  # noqa: PLC0415 - plugins import identity

    caps = SESSIONS.get(str(adapter or ""))
    return caps is not None and not caps.open_existing_dir


def _named_binding(conn: sqlite3.Connection, session: str) -> dict[str, Any] | None:
    """The attempt or routine generation whose binding mark this session named (DN049 §3.3),
    with ``live``: whether it still waits for this session (starting, the same valid generation,
    no session registered). A session whose mark went stale is revoked, never anyone else."""
    try:
        found = row_dict(
            conn.execute(
                "SELECT * FROM session_bindings WHERE session_id = ? ORDER BY seen_seq DESC "
                "LIMIT 1",
                (session,),
            ).fetchone()
        )
    except sqlite3.OperationalError:  # a projection from before binding marks
        return None
    if found is None:
        return None
    if found["kind"] == "routine":
        routine = row_dict(
            conn.execute(
                "SELECT status, session_ref FROM routine_sessions WHERE generation = ?",
                (found["generation"],),
            ).fetchone()
        )
        live = (
            routine is not None
            and routine["status"] == "starting"
            and routine["session_ref"] is None
        )
        return {**found, "live": live, "phase": "starting" if live else "replaced"}
    row = row_dict(
        conn.execute(
            "SELECT phase, generation, generation_valid, session_ref FROM attempts "
            "WHERE task_id = ? AND attempt = ?",
            (found["task_id"], found["attempt"]),
        ).fetchone()
    )
    live = not (
        row is None
        or row["phase"] != "starting"
        or not row["generation_valid"]
        or int(row["generation"]) != int(found["generation"])
        or row["session_ref"] is not None
    )
    return {**found, "live": live, "phase": str(row["phase"]) if row else "closed"}


def _routine_marked(conn: sqlite3.Connection, generation: int) -> bool:
    try:
        found = conn.execute(
            "SELECT 1 FROM session_bindings WHERE kind = 'routine' AND generation = ?",
            (generation,),
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    return found is not None


def binding_live(conn: sqlite3.Connection, found: Mapping[str, Any]) -> bool:
    """Whether a binding mark's attempt or routine generation still waits for its session."""
    if found["kind"] == "routine":
        routine = row_dict(
            conn.execute(
                "SELECT status, session_ref FROM routine_sessions WHERE generation = ?",
                (found["generation"],),
            ).fetchone()
        )
        return (
            routine is not None and routine["status"] == "starting" and not routine["session_ref"]
        )
    row = row_dict(
        conn.execute(
            "SELECT phase, generation, generation_valid, session_ref FROM attempts "
            "WHERE task_id = ? AND attempt = ?",
            (found["task_id"], found["attempt"]),
        ).fetchone()
    )
    return (
        row is not None
        and row["phase"] == "starting"
        and bool(row["generation_valid"])
        and int(row["generation"]) == int(found["generation"])
        and row["session_ref"] is None
    )


def binding_of(conn: sqlite3.Connection, binding: str) -> dict[str, Any] | None:
    """The binding mark ``binding`` as recorded, if it exists."""
    try:
        found = row_dict(
            conn.execute("SELECT * FROM session_bindings WHERE binding = ?", (binding,)).fetchone()
        )
    except sqlite3.OperationalError:
        return None
    return found


def _spare_of(conn: sqlite3.Connection, session: str) -> dict[str, Any] | None:
    """The spare-pool record of this session (DN038), if it was one."""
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
