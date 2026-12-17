"""The Dashboard app: ``tsw status serve``, also ``tsw dashboard`` (DN022).

A small HTTP server on the loopback address, started by the user in a terminal. Every page load
renders the Dashboard page from the ledger's projection with the user's direct actions as buttons;
a button runs :func:`tsw.direct.perform` on the ``status-app`` channel, the same implementation as
``tsw task accept``. Each task has its own read-only view at ``/tasks/<task>``
(:mod:`tsw.host.task_view`). Report links on the page are served read-only from ``runs/`` and
``legacy/``, and from ``work/`` only the registered outputs with the styles, images and fonts in
their directories (T341); a Markdown file asked for with ``?view=html`` comes back rendered
(:mod:`tsw.host.markdown`) for the page's document dialog (T278). The standing preferences have
their own page at ``/preferences`` (:mod:`tsw.host.preference_view`), whose forms record, replace
and revoke them as the user on the same channel, the same implementation as ``tsw preference
record`` / ``revoke`` (DN044 §1.2, T290). An embedding portal asks ``POST /workdeck/labels``
which of its sessions are this data directory's workers, orchestrators and routine sessions
(:mod:`tsw.host.session_labels`, T297). The pages link a home-screen manifest and icons, served at
the root (:mod:`tsw.host.pwa`, T355).

Requests are admitted only with this run's token (DN022 §1, DN008 §9; the hosted service
checks tokens against the hashes ``tsw dashboard open`` stored, T283): it is printed in the
terminal and put in the address the browser is opened with; the first visit trades it for an
HttpOnly, SameSite=Strict cookie and drops it from the address. A button request must also carry
the token in a header, and ``Host`` and ``Origin`` must name this server, so neither another page
nor a rebound host name can press a button. The label query only reads, so it needs the cookie
and ``Host`` but not the header token, which an embedding portal's proxy does not add.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterable, Mapping
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlsplit

from tsw import direct
from tsw.config import load_config
from tsw.context.index import index_path, read_card
from tsw.errors import TswError, rejected
from tsw.events import Event, utc_now
from tsw.home import Home
from tsw.host import (
    accept_dialog,
    delivery,
    new_task,
    pwa,
    status_assets,
    workdeck,
    workdeck_metrics,
)
from tsw.host import answer as answering
from tsw.host.markdown import MAX_SOURCE_CHARS, render_markdown, render_page
from tsw.host.preference_view import (
    collect_preferences,
    parse_filter,
    render_preferences_snapshot,
)
from tsw.host.session_labels import LABELS_PATH, MAX_LABELS_BODY, answer, requested_ids
from tsw.host.status import (
    OUTPUT_TYPES,
    AppView,
    Revision,
    card_details_html,
    collect_board,
    collect_flow,
    orchestrator_adapter,
    outputs_by_task,
    pending_asks,
    render_board,
    render_flow_api,
    work_parts,
)
from tsw.host.task_view import Step, apply_timeline_event, card_state, not_found, render_task
from tsw.host.version import REPO_ROOT
from tsw.ledger import Ledger
from tsw.machine.ask_user import dashboard_tagged
from tsw.machine.model import loads
from tsw.plugins import words
from tsw.projection import REDUCER_VERSION, projected_tail, stored_version
from tsw.storage.fs import FsStorage
from tsw.tasks import KINDS, STATUS_LABELS

HEALTH_PATH = "/healthz"
# Minimum uncompressed payload size and dynamic gzip level (DN022 §13.1).
GZIP_MIN_BYTES = 512
GZIP_LEVEL = 4
_MASK_PREFIX = "m1."
_NON_ASSET_JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})
# How often a Dashboard that workdeck starts again checks whether a newer tsw rebuilt the
# projection (DN032 T7); tests check more often.
OUTDATED_CHECK_SECONDS = 5.0
OUTDATED_CHECK_ENV = "TSW_OUTDATED_CHECK_SECONDS"
# The cookie is named per port: browsers share cookies across the ports of one host.
COOKIE = "tsw_status"
TOKEN_HEADER = "X-TSW-Token"
# The reason a write request with a stale page token is refused with (T6; status_app.js).
TOKEN_INVALID = "token_invalid"
# Files a page may link to (``tsw.host.status.link_for``), served read-only.
SERVED_DIRS = ("runs", "legacy")
# In ``work/`` only the registered outputs, and the styles, images and fonts in their directories
# (DN029, T341).
WORK_DIR = "work"
WORK_RESOURCES = frozenset(
    {".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp"}
    | {".woff", ".woff2", ".ttf", ".otf"}
)
# Pages directly in an attempt's work directory, served without registration (DN029, T409).
WORK_PAGES = frozenset({".md", ".html"})
NOT_REGISTERED = "不是已登记的产出"
WORK_GONE = "文件不存在（执行目录可能已清理）"
MAX_BODY = 16 * 1024
# How long in all, and how much, a connection is read after its answer before it is closed
# (_Server).
LINGER_SECONDS = 2.0
LINGER_BYTES = 8 << 20
# How long an idle HTTP/1.1 Keep-Alive connection waits for the next request before closing.
KEEPALIVE_TIMEOUT = 15.0
# The preference page's retries (command_id) remembered by one server run.
REMEMBERED_COMMANDS = 256
COMMAND_ID = re.compile(r"[A-Za-z0-9_-]{8,80}")
# Served documents (reports) keep their own images and styles but run no script in this origin.
SERVED_CSP = (
    "default-src 'self'; script-src 'none'; object-src 'none'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
)


def _strings(value: Any) -> tuple[str, ...]:
    items: list[Any] = value if isinstance(value, list) else []  # pyright: ignore[reportUnknownVariableType]
    return tuple(str(item) for item in items)


def without_token(path: str, query: list[tuple[str, str]]) -> str:
    """Where a page opened with ``?token=`` goes once signed in: that page, minus the token.

    The root stays ``/`` as before; any other page is addressed relative to itself, so it resolves
    under a proxy's path prefix even when the proxy does not rewrite ``Location`` (DN022 §5).
    """
    rest = urlencode([(key, value) for key, value in query if key != "token"])
    suffix = f"?{rest}" if rest else ""
    if path == "/":
        return "/" + suffix
    return "./" + path.rsplit("/", 1)[1] + suffix


def mask_token(token: str) -> str:
    """Per-response XOR-masked write token embedded in HTML to prevent BREACH (DN022 §13.1)."""
    raw = token.encode("utf-8")
    mask = secrets.token_bytes(len(raw))
    masked = bytes(a ^ b for a, b in zip(raw, mask, strict=True))
    m_b64 = base64.urlsafe_b64encode(mask).decode("ascii").rstrip("=")
    x_b64 = base64.urlsafe_b64encode(masked).decode("ascii").rstrip("=")
    return f"{_MASK_PREFIX}{m_b64}.{x_b64}"


def unmask_token(presented: str) -> str:
    """Decode a masked ``X-TSW-Token`` header (or pass through an unmasked raw token)."""
    if not presented.startswith(_MASK_PREFIX):
        return presented
    parts = presented[len(_MASK_PREFIX) :].split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return ""
    try:

        def _dec(value: str) -> bytes:
            pad = "=" * (-len(value) % 4)
            return base64.urlsafe_b64decode(value + pad)

        mask = _dec(parts[0])
        masked = _dec(parts[1])
    except (ValueError, binascii.Error):
        return ""
    if not mask or len(mask) != len(masked):
        return ""
    try:
        return bytes(a ^ b for a, b in zip(masked, mask, strict=True)).decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _accepts_gzip(header: str | None) -> bool:
    """Whether an ``Accept-Encoding`` header allows ``gzip`` (respecting ``q=0``)."""
    if not header:
        return False
    for raw in header.split(","):
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        if not parts:
            continue
        coding = parts[0].lower()
        if coding not in ("gzip", "x-gzip"):
            continue
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
        if q > 0:
            return True
    return False


def _compressible(content_type: str) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    return mime.startswith("text/") or mime in (
        "application/json",
        "application/javascript",
        "application/manifest+json",
        "image/svg+xml",
    )


def _etag_matches(header: str | None, etag: str) -> bool:
    """RFC 9110 weak comparison for ``If-None-Match`` against ``etag``."""
    if not header or not etag:
        return False
    target = etag[2:] if etag.startswith("W/") else etag
    for raw in header.split(","):
        token = raw.strip()
        if token == "*":
            return True
        candidate = token[2:] if token.startswith("W/") else token
        if candidate == target:
            return True
    return False


def _apply_history_event(out: dict[str, list[Revision]], event: Event) -> None:
    """Fold one ledger event into ``out`` for :func:`history` and :class:`_EventCache`."""
    data: Mapping[str, Any] = event.data
    task_id = event.task_id
    if task_id is None:
        return
    if event.type == "task.renumbered":
        out[str(data["to"])] = out.pop(str(data["from"]), [])
        return
    past = out.setdefault(task_id, [])
    if event.type in ("task.registered", "import.task_imported"):
        past.clear()  # a new task under this number, or an import replacing the snapshot
        how = "登记" if event.type == "task.registered" else "导入"
        revision, words = event.revision or 1, ""
        goal, acceptance = str(data.get("goal") or ""), _strings(data.get("acceptance"))
    elif event.type == "task.requirement_changed":
        source: Mapping[str, Any] = data.get("user_source") or {}
        how, revision = "需求变更", int(data["revision"])
        words = str(source.get("text") or "")
        goal, acceptance = str(data.get("goal") or ""), _strings(data.get("acceptance"))
    elif event.type == "task.user_rejected" and past:
        how, revision = "用户退回", int(data["revision"])
        words = str(data.get("reason") or "")
        goal, acceptance = past[-1].goal, past[-1].acceptance
    else:
        return
    past.append(Revision(revision, event.time, how, goal, acceptance, words))


def history(events: Iterable[Event]) -> dict[str, list[Revision]]:
    """Every revision of every task's requirement, oldest first, read from the ledger.

    A revision starts with the registration or an import (DN005: the imported revision is where
    the history here begins), a requirement change (with the user's words) or a rejection (T23:
    the requirement stays, the user's reason is recorded). A renumbered task (``task.renumbered``)
    takes its history to the new number; the old number starts afresh if it is used again.
    """
    out: dict[str, list[Revision]] = {}
    for event in events:
        _apply_history_event(out, event)
    return {task_id: past for task_id, past in out.items() if past}


class _EventCache:
    """In-memory incremental cache of ledger event folds keyed by ``(projected_seq, checksum)``
    (DN022 §13.3). Catches up via ``read(since=seq)`` on normal appends and falls back to a full
    rebuild whenever sequence rolls back or checksums diverge."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.loaded = False
        self.seq = 0
        self.checksum = ""
        self.history: dict[str, list[Revision]] = {}
        self.timelines: dict[str, list[Step]] = {}
        self.seq_checksums: dict[int, str] = {}
        self.hits = 0
        self.incremental_reads = 0
        self.full_reads = 0

    def sync(
        self, storage: Any, target_seq: int, target_checksum: str
    ) -> tuple[dict[str, list[Revision]], dict[str, list[Step]], dict[int, str]]:
        with self._lock:
            if self.loaded and self.seq == target_seq and self.checksum == target_checksum:
                self.hits += 1
                return self._snapshot()
            if self.loaded and target_seq > self.seq:
                delta = [e for e in storage.read(since=self.seq) if e.sequence <= target_seq]
                continuous = (
                    bool(delta)
                    and delta[0].sequence == self.seq + 1
                    and delta[-1].sequence == target_seq
                    and (not target_checksum or delta[-1].checksum == target_checksum)
                    and (self.seq == 0 or not self.checksum or delta[0].prev == self.checksum)
                )
                if continuous:
                    for event in delta:
                        self._fold(event)
                    self.seq = target_seq
                    self.checksum = target_checksum
                    self.incremental_reads += 1
                    return self._snapshot()
            # Full read fallback: build into fresh dicts first so an I/O error never corrupts
            # the previously cached snapshot (DN022 §13.3).
            new_history: dict[str, list[Revision]] = {}
            new_timelines: dict[str, list[Step]] = {}
            new_checksums: dict[int, str] = {}
            events = [e for e in storage.read(since=0) if e.sequence <= target_seq]
            for event in events:
                _apply_history_event(new_history, event)
                apply_timeline_event(new_timelines, event)
                new_checksums[event.sequence] = event.checksum
            self.history = new_history
            self.timelines = new_timelines
            self.seq_checksums = new_checksums
            self.loaded = True
            self.seq = target_seq
            self.checksum = target_checksum
            self.full_reads += 1
            return self._snapshot()

    def _fold(self, event: Event) -> None:
        _apply_history_event(self.history, event)
        apply_timeline_event(self.timelines, event)
        self.seq_checksums[event.sequence] = event.checksum

    def _snapshot(
        self,
    ) -> tuple[dict[str, list[Revision]], dict[str, list[Step]], dict[int, str]]:
        return (
            {k: list(v) for k, v in self.history.items() if v},
            {k: list(v) for k, v in self.timelines.items() if v},
            dict(self.seq_checksums),
        )


def attempt_repos(conn: sqlite3.Connection, parts: list[str]) -> frozenset[str] | None:
    """For ``work/<task>/<attempt>/...`` of an attempt the ledger has, the names of the task's
    repositories (primary and extra, DN039 §1), case-folded: the worktree directories in the
    attempt's work directory (DN029, T409). None for any other path."""
    if len(parts) < 4:
        return None
    row = conn.execute(
        "SELECT t.repo, t.extra_repos FROM attempts a JOIN tasks t ON t.task_id = a.task_id"
        " WHERE a.task_id = ? AND a.attempt = ?",
        (parts[1], parts[2]),
    ).fetchone()
    if row is None:
        return None
    try:
        extra: object = json.loads(row["extra_repos"] or "[]")
    except ValueError:
        extra = []
    names = [str(row["repo"])]
    if isinstance(extra, list):
        names.extend(name for name in cast("list[object]", extra) if isinstance(name, str))
    return frozenset(name.casefold() for name in names if name)


def in_attempt(
    rest: list[str], repos: frozenset[str], attempt_dir: Path | None = None
) -> str | None:
    """What the path ``rest`` below an attempt's work directory is when served without
    registration (DN029, T409): ``"page"`` for a ``.md`` or ``.html`` page directly in it,
    ``"resource"`` for a style, image or font outside the task's repository worktrees; None
    otherwise, and for any segment starting with ``.``. With ``attempt_dir`` (the real
    directory, ``rest`` then the real path below it) no directory on the way, the attempt's
    own included, may be a git working tree."""
    if not rest or any(part.startswith(".") for part in rest):
        return None
    suffix = PurePosixPath(rest[-1]).suffix.lower()
    if len(rest) == 1 and suffix in WORK_PAGES:
        kind = "page"
    elif suffix in WORK_RESOURCES and rest[0].casefold() not in repos:
        kind = "resource"
    else:
        return None
    if attempt_dir is not None:
        for depth in range(len(rest)):
            if attempt_dir.joinpath(*rest[:depth], ".git").exists():
                return None
    return kind


class StatusApp:
    """The state shared by the request handlers of one ``tsw status serve`` run."""

    def __init__(
        self,
        home: Home,
        token: str | None = None,
        *,
        cookie_max_age: int | None = None,
        health: Mapping[str, Any] | None = None,
        verify: Callable[[str], bool] | None = None,
    ) -> None:
        self.home = home
        self.token = token or secrets.token_urlsafe(24)
        # The hosted service (T283, CC022): tokens checked against the stored hashes (each
        # browser keeps its own), a persistent cookie, and a token-free /healthz.
        self.verify = verify
        self.cookie_max_age = cookie_max_age
        self.health = dict(health) if health is not None else None
        self.instance = secrets.token_hex(4)
        self.port = 0
        self._count = 0
        self._lock = threading.Lock()
        # The message reference given to each command_id the preference page sent, so a retry
        # carries the same source and the ledger returns the first result (PR #53 review).
        self._refs: dict[str, str] = {}
        # Answers delivered to workers' sessions, by command_id (DN025, T357): a retry of
        # the same answer is not delivered again, and the page follows it by its command_id.
        self._answers: dict[str, dict[str, Any]] = {}
        self._deliver_lock = threading.Lock()
        # Where running sessions publish their inboxes; tests point it at their own folder.
        self.sessions_dir: Path | None = None
        # 「新建任务」: the user's requests handed to the orchestrator (DN026, T363).
        self.requests = new_task.Requests()
        # The 验收对话框's submissions (DN024, T376).
        self.accepts = accept_dialog.Accepts()
        # Why writes are refused right now: the hosted service is updating tsw after Claude app
        # closed (DN033, T398); None otherwise.
        self.updating: str | None = None
        # Incremental ledger-event fold cache keyed by (projected_seq, checksum) (DN022 §13.3).
        self._events = _EventCache()

    @staticmethod
    def _token_tag(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]

    def _board_etag(
        self, seq: int, checksum: str, spares: int, spares_needed: bool, token: str, *, adapter: str
    ) -> str:
        return (
            f'W/"b-{seq}-{checksum[:8]}-{spares}-{int(spares_needed)}-'
            f'{quote(adapter, safe="")}-{self._token_tag(token)}-{status_assets.ASSETS_VERSION}"'
        )

    def _task_etag(self, task_id: str, seq: int, checksum: str, token: str) -> str:
        idx = index_path(self.home)
        try:
            idx_stamp = f"{idx.stat().st_mtime_ns:x}"
        except OSError:
            idx_stamp = "0"
        return (
            f'W/"t-{quote(task_id, safe="")}-{seq}-{checksum[:8]}-{idx_stamp}-'
            f'{self._token_tag(token)}-{status_assets.ASSETS_VERSION}"'
        )

    def _preferences_etag(self, query: str, seq: int, checksum: str, token: str) -> str:
        qhash = hashlib.sha256(query.encode("utf-8")).hexdigest()[:8]
        return (
            f'W/"p-{seq}-{checksum[:8]}-{qhash}-{self._token_tag(token)}-'
            f'{status_assets.ASSETS_VERSION}"'
        )

    def _flow_etag(self, seq: int, checksum: str, *, archived: bool, fu: bool, refs: bool) -> str:
        return (
            f'W/"f-{seq}-{checksum[:8]}-{int(archived)}{int(fu)}{int(refs)}-'
            f'{status_assets.ASSETS_VERSION}"'
        )

    def _brief_etag(self, task_id: str, seq: int, checksum: str) -> str:
        return (
            f'W/"br-{quote(task_id, safe="")}-{seq}-{checksum[:8]}-{status_assets.ASSETS_VERSION}"'
        )

    def _search_etag(self, query: str, seq: int, checksum: str) -> str:
        qhash = hashlib.sha256(query.encode("utf-8")).hexdigest()[:12]
        return f'W/"s-{seq}-{checksum[:8]}-{qhash}"'

    def workdeck_manifest(self) -> dict[str, Any]:
        """This Dashboard's workdeck plugin manifest: its own interpreter, product checkout and
        data directory, so the hosted service and a terminal run give the same one."""
        return workdeck.manifest(self.home.root, python=sys.executable, checkout=REPO_ROOT)

    def admits(self, token: str) -> bool:
        """Whether a presented token signs in: this run's, or one the hosted service lists."""
        if not token:
            return False
        if self.verify is not None:
            return self.verify(token)
        return hmac.compare_digest(token, self.token)

    def next_ref(self) -> str:
        with self._lock:
            self._count += 1
            return f"status-app:{self.instance}:{self._count}"

    def ref_for(self, command_id: str | None) -> str:
        """The message reference of a request: a new one, or for a command_id seen before (a
        retry) the one it had. After a restart a retry gets a new reference, so the ledger
        refuses it as a different command rather than recording it twice."""
        if command_id is None:
            return self.next_ref()
        with self._lock:
            found = self._refs.get(command_id)
            if found is None:
                self._count += 1
                found = f"status-app:{self.instance}:{self._count}"
                if len(self._refs) >= REMEMBERED_COMMANDS:
                    self._refs.pop(next(iter(self._refs)))
                self._refs[command_id] = found
            return found

    def ledger(self) -> tuple[Ledger, Any]:
        config = load_config(self.home)
        if not config.valid:
            return Ledger(self.home), config
        storage = FsStorage(
            self.home, segment_max_bytes=int(config.get("ledger.segment_max_mb")) << 20
        )
        ledger = Ledger(
            self.home, storage, checkpoint_every=int(config.get("ledger.checkpoint_every"))
        )
        return ledger, config

    def board_version(self, token: str | None = None) -> dict[str, Any]:
        """``GET /api/version`` (DN022 §13.4): lightweight poll telling auto-refresh whether the
        board changed without rendering HTML or reading events."""
        raw_token = token or self.token
        ledger, config = self.ledger()
        spares_needed = new_task.needs_spares(config)
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            spares = new_task.available_count(conn, config, self.sessions_dir)
        main_adapter = orchestrator_adapter(config)
        etag = self._board_etag(
            tail.sequence, tail.checksum, spares, spares_needed, raw_token, adapter=main_adapter
        )
        return {
            "ok": True,
            "seq": tail.sequence,
            "checksum": tail.checksum[:12],
            "etag": etag,
            "spares": spares,
        }

    def page_response(
        self, token: str | None = None, if_none_match: str | None = None
    ) -> tuple[str | None, str]:
        """Render the board outside ``COMMIT_LOCK``; returns ``(None, etag)`` on 304 match."""
        raw_token = token or self.token
        ledger, config = self.ledger()
        spares_needed = new_task.needs_spares(config)
        main_adapter = orchestrator_adapter(config)
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            spares = new_task.available_count(conn, config, self.sessions_dir)
            etag = self._board_etag(
                tail.sequence, tail.checksum, spares, spares_needed, raw_token, adapter=main_adapter
            )
            if _etag_matches(if_none_match, etag):
                return None, etag
            actions: dict[str, tuple[tuple[str, ...], str | None]] = {}
            for row in conn.execute("SELECT * FROM tasks WHERE status != 'archived'"):
                found = direct.availability(conn, row)
                actions[str(row["task_id"])] = (found.actions, found.cancel_blocked)
            snap = collect_board(conn, include_flow_refs=False, include_prefs=True)
        # Render HTML outside COMMIT_LOCK so slow formatting never blocks ledger writers.
        with words.using_config(config):
            view = AppView(
                token=mask_token(raw_token),
                actions=actions,
                spares=spares,
                spares_needed=spares_needed,
                etag=etag,
            )
            return render_board(snap, view, main_adapter=main_adapter), etag

    def page(self, token: str | None = None) -> str:
        """The board; ``token`` is the requesting browser's, which its buttons send back."""
        rendered, _ = self.page_response(token)
        assert rendered is not None
        return rendered

    def task_page_response(
        self,
        task_id: str,
        token: str | None = None,
        if_none_match: str | None = None,
    ) -> tuple[bool, str | None, str]:
        """The task's view (DN022 §4, §13.3); ``(True, None, etag)`` on 304 match."""
        raw_token = token or self.token
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            etag = self._task_etag(task_id, tail.sequence, tail.checksum, raw_token)
            if row is not None and _etag_matches(if_none_match, etag):
                return True, None, etag
        # Sync incremental event cache outside COMMIT_LOCK first so any cold full read never
        # holds the lock or a SQLite read transaction.
        past, timelines, checksums = self._events.sync(ledger.storage, tail.sequence, tail.checksum)
        ro_conn = sqlite3.connect(
            f"{ledger.projection.path.resolve().as_uri()}?mode=ro",
            uri=True,
            isolation_level=None,
            timeout=30,
        )
        ro_conn.row_factory = sqlite3.Row
        try:
            # Explicit BEGIN pins every SELECT in render_task to one consistent SQLite snapshot
            # (DN022 §13.3); re-align ETag and event cache if a commit landed before BEGIN.
            ro_conn.execute("BEGIN")
            ro_tail = projected_tail(ro_conn)
            etag = self._task_etag(task_id, ro_tail.sequence, ro_tail.checksum, raw_token)
            row = ro_conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is not None and _etag_matches(if_none_match, etag):
                return True, None, etag
            if ro_tail != tail:
                past, timelines, checksums = self._events.sync(
                    ledger.storage, ro_tail.sequence, ro_tail.checksum
                )
            steps = timelines.get(task_id, [])
            with words.using_config(config):
                actions: dict[str, tuple[tuple[str, ...], str | None]] = {}
                if row is not None:
                    found = direct.availability(ro_conn, row)
                    actions[task_id] = (found.actions, found.cancel_blocked)
                view = AppView(token=mask_token(raw_token), actions=actions, history=past)
                # The index card is read without touching the index (DN028 §2, T278).
                card = card_state(
                    ro_conn,
                    task_id,
                    read_card(index_path(self.home), task_id),
                    checksums,
                    max((s.sequence for s in steps), default=0),
                )
                page = render_task(ro_conn, task_id, view, steps, card)
                if page is None:
                    return False, not_found(task_id, view), ""
                return True, page, etag
        finally:
            with contextlib.suppress(sqlite3.Error):
                ro_conn.execute("ROLLBACK")
            ro_conn.close()

    def task_page(self, task_id: str, token: str | None = None) -> tuple[bool, str]:
        """The task's view (DN022 §4); False with the not-found page when there is no task."""
        found, page, _ = self.task_page_response(task_id, token)
        assert page is not None
        return found, page

    def flow_response(
        self, query: str = "", if_none_match: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """``GET /api/flow?archived=0|1&fu=0|1&refs=0|1`` (DN022 §13.5)."""
        params = parse_qs(query)
        archived = params.get("archived", ["0"])[0] == "1"
        fu = params.get("fu", ["1"])[0] != "0"
        refs = params.get("refs", ["0"])[0] == "1"
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            etag = self._flow_etag(
                tail.sequence, tail.checksum, archived=archived, fu=fu, refs=refs
            )
            if _etag_matches(if_none_match, etag):
                return None, etag
            snap = collect_flow(conn, include_refs=True)
        with words.using_config(config):
            return render_flow_api(snap, archived=archived, fu=fu, refs=refs), etag

    def brief_response(
        self, task_id: str, if_none_match: str | None = None
    ) -> tuple[dict[str, Any] | None, str, bool]:
        """``GET /api/tasks/<id>/brief`` (DN022 §13.5): lazy brief, earlier revisions and
        collapsible details for one board card. Returns ``(payload, etag, found)``."""
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is None:
                return None, "", False
            etag = self._brief_etag(task_id, tail.sequence, tail.checksum)
            if _etag_matches(if_none_match, etag):
                return None, etag, True
            row_dict = dict(row)
            att_row = (
                conn.execute(
                    "SELECT * FROM attempts WHERE task_id = ? AND attempt = ?",
                    (task_id, row_dict["current_attempt"]),
                ).fetchone()
                if row_dict.get("current_attempt")
                else None
            )
            attempt_dict = dict(att_row) if att_row is not None else None
            outputs = outputs_by_task(conn).get(task_id, [])
            note_row = conn.execute(
                "SELECT text FROM task_notes WHERE task_id = ? ORDER BY sequence DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            note = str(note_row["text"]) if note_row is not None else None
            ask_row = conn.execute(
                "SELECT 1 FROM input_requests r JOIN in_session_requests s "
                "ON s.request_id = r.request_id WHERE r.task_id = ? AND r.status = 'pending' "
                "AND r.kind = 'in_session' AND s.asked_at IS NOT NULL LIMIT 1",
                (task_id,),
            ).fetchone()
            has_ask = ask_row is not None
        past, _, _ = self._events.sync(ledger.storage, tail.sequence, tail.checksum)
        payload = card_details_html(
            row_dict,
            attempt_dict,
            outputs,
            note,
            past.get(task_id, []),
            has_ask=has_ask,
            up="",
        )
        return payload, etag, True

    def search_response(
        self, query: str = "", if_none_match: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """``GET /api/board/search?q=...`` (DN022 §13.5): lightweight full-text search across
        non-archived tasks' briefs, earlier revisions and latest notes."""
        params = parse_qs(query)
        q = params.get("q", [""])[0].strip()
        terms = [w for w in q.lower().split() if w]
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            tail = projected_tail(conn)
            etag = self._search_etag(q, tail.sequence, tail.checksum)
            if _etag_matches(if_none_match, etag):
                return None, etag
            if not terms:
                return {"ok": True, "q": q, "task_ids": []}, etag
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT task_id, title, repo, status, substate, kind, goal, acceptance, "
                    "current_attempt, pause, done_at, accepted_at "
                    "FROM tasks WHERE status != 'archived' ORDER BY registered_seq"
                )
            ]
            notes = {
                str(r["task_id"]): str(r["text"])
                for r in conn.execute(
                    "SELECT task_id, text FROM task_notes n WHERE sequence = "
                    "(SELECT MAX(sequence) FROM task_notes m WHERE m.task_id = n.task_id)"
                )
            }
            branches = {
                (str(r["task_id"]), str(r["attempt"])): str(r["branch"] or "")
                for r in conn.execute("SELECT task_id, attempt, branch FROM attempts")
            }
            outputs = outputs_by_task(conn)
            deps: dict[str, list[str]] = {}
            for r in conn.execute("SELECT task_id, dep_id FROM dependencies"):
                deps.setdefault(str(r["task_id"]), []).append(str(r["dep_id"]))
            asking = pending_asks(conn)
            sources: dict[str, list[str]] = {}
            for r in conn.execute(
                "SELECT task_id, follow_up_id, converted_to FROM follow_ups "
                "WHERE converted_to IS NOT NULL"
            ):
                sources.setdefault(str(r["converted_to"]), []).extend(
                    (str(r["task_id"]), str(r["follow_up_id"]))
                )
        past, _, _ = self._events.sync(ledger.storage, tail.sequence, tail.checksum)
        matched: list[str] = []
        for row in rows:
            tid = str(row["task_id"])
            status = str(row["status"] or "")
            kind = str(row["kind"] or "")
            parts: list[str] = [
                tid,
                str(row["title"] or ""),
                str(row["repo"] or ""),
                status,
                STATUS_LABELS.get(status, status),
                str(row["substate"] or ""),
                kind,
                KINDS.get(kind, kind),
                str(row["goal"] or ""),
                str(row["done_at"] or ""),
                str(row["accepted_at"] or ""),
                notes.get(tid, ""),
                branches.get((tid, str(row["current_attempt"] or "")), ""),
            ]
            acc: list[Any] = loads(row["acceptance"], []) or []
            parts.extend(str(a) for a in acc)
            for out_item in outputs.get(tid, []):
                parts.extend(
                    (
                        out_item.label,
                        out_item.ref,
                        out_item.kind,
                        OUTPUT_TYPES.get(out_item.kind, out_item.kind),
                        str(out_item.delivery or ""),
                        str(out_item.role or ""),
                    )
                )
            parts.extend(deps.get(tid, ()))
            parts.extend(sources.get(tid, ()))
            ask = asking.get(tid)
            if ask is not None:
                parts.extend((str(ask.get("request_id") or ""), str(ask.get("question") or "")))
            pause_data: dict[str, Any] = loads(row["pause"], None) or {}
            if pause_data:
                parts.extend(
                    str(pause_data.get(k) or "")
                    for k in ("category", "owner", "next_action", "resume_condition")
                )
            for rev in past.get(tid, []):
                parts.extend((rev.how, rev.goal, rev.words))
                parts.extend(rev.acceptance)
            haystack = "\n".join(p for p in parts if p).lower()
            if all(term in haystack for term in terms):
                matched.append(tid)
        return {"ok": True, "q": q, "task_ids": matched}, etag

    def work_file(self, path: str) -> tuple[Path | None, str]:
        """The file a ``work/`` path names when it is a registered output or a style, image or
        font in a registered output's directory (DN029, T341), or a page directly in an
        attempt's work directory or a style, image or font that one may use (T409); else None
        and why. Links and junctions are resolved: the file stays in its task's
        ``work/<task>/``, a resource also in its output's directory, and what is served without
        registration in the attempt's directory, out of its repositories and dot paths."""
        parts = work_parts(path)
        if parts is None:
            return None, NOT_REGISTERED
        resource = Path(parts[-1]).suffix.lower() in WORK_RESOURCES
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            rows = conn.execute(
                "SELECT task_id, ref FROM outputs WHERE substr(ref, 1, 5) = 'work/'"
            ).fetchall()
            repos = attempt_repos(conn, parts)
        found, why = self._registered_work_file(path, parts, resource, rows)
        kind = None if repos is None else in_attempt(parts[3:], repos)
        if found is not None or repos is None or kind is None:
            return found, why
        target = self.home.root.joinpath(*parts)
        if not target.exists():
            return None, WORK_GONE
        # The task's work directory bounds it too (DN029, as for registered outputs): an attempt
        # directory that is itself a link out of it hands nothing out.
        task_dir = self.home.root.joinpath(WORK_DIR, parts[1]).resolve()
        attempt_dir = self.home.root.joinpath(*parts[:3]).resolve()
        real = target.resolve()
        if (
            real.is_file()
            and attempt_dir.is_relative_to(task_dir)
            and real.is_relative_to(attempt_dir)
            # The file a link leads to is of the kind asked for: a page name does not hand out
            # an image, nor an image name a page.
            and in_attempt(list(real.relative_to(attempt_dir).parts), repos, attempt_dir) == kind
        ):
            return real, ""
        return None, NOT_REGISTERED

    def _registered_work_file(
        self, path: str, parts: list[str], resource: bool, rows: list[sqlite3.Row]
    ) -> tuple[Path | None, str]:
        """A registered output, or a resource in its directory (DN029, T341)."""
        # (task's work directory, directory the file must stay in, whether only resources pass)
        bounds: list[tuple[Path, Path, bool]] = []
        for row in rows:
            ref = str(row["ref"])
            own = work_parts(ref)
            if own is None or own[1] != str(row["task_id"]):
                continue  # not in its own task's work directory
            root = self.home.root.joinpath(WORK_DIR, own[1])
            if ref == path:
                bounds.append((root, root, False))
            elif resource and own[1] == parts[1] and path.startswith(ref.rsplit("/", 1)[0] + "/"):
                bounds.append((root, self.home.root.joinpath(*own[:-1]), True))
        if not bounds:
            return None, NOT_REGISTERED
        target = self.home.root.joinpath(*parts)
        if not target.exists():
            return None, WORK_GONE
        real = target.resolve()
        for root, folder, only_resources in bounds:
            if (
                real.is_file()
                and real.is_relative_to(root.resolve())
                and real.is_relative_to(folder.resolve())
                # A link named like a style may not hand out the page or data file it leads to.
                and (not only_resources or real.suffix.lower() in WORK_RESOURCES)
            ):
                return real, ""
        return None, NOT_REGISTERED

    def preferences_page_response(
        self,
        query: str = "",
        token: str | None = None,
        if_none_match: str | None = None,
    ) -> tuple[str | None, str]:
        """The standing-preferences page (DN044 §2, DN022 §13.3); ``(None, etag)`` on 304."""
        raw_token = token or self.token
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            tail = projected_tail(conn)
            etag = self._preferences_etag(query, tail.sequence, tail.checksum, raw_token)
            if _etag_matches(if_none_match, etag):
                return None, etag
            snap = collect_preferences(conn)
        with words.using_config(config):
            view = AppView(token=mask_token(raw_token), actions={})
            return render_preferences_snapshot(snap, view, parse_filter(query)), etag

    def preferences_page(self, query: str = "", token: str | None = None) -> str:
        """The standing-preferences page (DN044 §2, T290) for the address's filter."""
        rendered, _ = self.preferences_page_response(query, token)
        assert rendered is not None
        return rendered

    def labels(self, body: Any) -> dict[str, Any]:
        """The session labels an embedding portal asked for (DN018 §2, T297); reads only."""
        ids = requested_ids(body)
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            return answer(conn, ids)

    def metrics(self) -> str:
        """The usage metrics page for an embedding portal (DN018 §2a, T427); reads only."""
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            return workdeck_metrics.page(conn)

    def preference(self, action: str, ref: str | None, body: dict[str, Any]) -> dict[str, Any]:
        """Record (``ref`` None; with ``supersedes`` a replacement) or revoke ``ref`` as the user
        on the ``status-app`` channel (DN044 §1.2): the words typed on the page are the source's
        text, and every rule is the tool's."""
        fields = ("scope", "topic", "text") if action == "record" else ("reason",)
        values: dict[str, str] = {}
        for name in fields:
            value = body.get(name)
            if not isinstance(value, str) or not value.strip():
                raise rejected(f"缺少或无效的字段：{name}", reason="invalid_input", field=name)
            values[name] = value
        if action == "record":
            listed = body.get("supersedes")
            refs: list[Any] = listed if isinstance(listed, list) else []  # pyright: ignore[reportUnknownVariableType]
            if listed is not None and (
                not isinstance(listed, list) or not all(isinstance(r, str) and r for r in refs)
            ):
                raise rejected(
                    "supersedes 应为编号数组", reason="invalid_input", field="supersedes"
                )
            scope = values["scope"].strip()
            payload: dict[str, Any] = {
                "topic": values["topic"],
                "text": values["text"],
                "scope": scope,
                "supersedes": [str(r).strip() for r in refs],
            }
            target: list[Any] = ["preference", scope, "standing"]
            words = values["text"]
        elif action == "revoke" and ref:
            payload = {"ref": ref, "reason": values["reason"]}
            target = ["preference", ref, "revoke"]
            words = values["reason"]
        else:
            raise rejected("未知的操作", reason="invalid_input", action=action)
        # One confirmed submission keeps its command_id across retries (PR #53 review).
        command_id = body.get("command_id")
        if command_id is not None and (
            not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id)
        ):
            raise rejected("command_id 无效", reason="invalid_input", field="command_id")
        ledger, config = self.ledger()
        config.require_valid()
        return direct.preference(
            ledger,
            config,
            action,
            payload,
            target=target,
            channel="status-app",
            message_ref=self.ref_for(command_id),
            text=words,
            command_id=command_id,
        )

    def act(self, task_id: str, action: str, body: dict[str, Any]) -> dict[str, Any]:
        revision = body.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise rejected("缺少页面上显示的 revision", reason="invalid_input")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise rejected("理由应为文本", reason="invalid_input")
        label = direct.ACTIONS[action][2] if action in direct.ACTIONS else action
        text = f"在 Dashboard 页面点击「{label}」：{task_id} revision {revision}" + (
            f"；理由：{reason}" if reason else ""
        )
        ledger, config = self.ledger()
        config.require_valid()
        return direct.perform(
            ledger,
            config,
            action,
            task_id,
            channel="status-app",
            message_ref=self.next_ref(),
            text=text,
            revision=revision,
            reason=reason,
        )

    def follow_ups(self, task_id: str) -> dict[str, Any]:
        """``GET /api/tasks/<task>/follow-ups``: the 验收对话框's list (read-only, T376)."""
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            return accept_dialog.listing(conn, task_id)

    def accept_with(
        self, task_id: str, body: Mapping[str, Any]
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        """「验收」 from the 验收对话框 (DN024, T376): the acceptance is recorded as the
        user on the ``status-app`` channel, then the follow-up picks go to the orchestrator as
        the user's words. A retry with the same command_id records nothing twice."""
        ledger, config = self.ledger()
        config.require_valid()
        command_id = body.get("command_id")
        revision = body.get("revision")

        def accept() -> dict[str, Any]:
            assert isinstance(command_id, str) and isinstance(revision, int)
            return direct.perform(
                ledger,
                config,
                "accept",
                task_id,
                channel="status-app",
                message_ref=self.ref_for(command_id),
                text=f"在 Dashboard 验收对话框中点击「验收」：{task_id} revision {revision}",
                revision=revision,
                command_id=command_id,
            )

        with words.using_config(config):
            status, result = self.accepts.submit(
                ledger, config, task_id, body, accept, sessions_dir=self.sessions_dir
            )
        return HTTPStatus(status), result

    def answer(self, task_id: str, body: Mapping[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        """Deliver the user's answer to the worker's session (DN025 item 4): nothing is
        recorded here; the hook records the words in that session and the worker registers them."""
        request_id, text = body.get("request_id"), body.get("text")
        command_id, late = body.get("command_id"), body.get("late", False)
        if not isinstance(request_id, str) or not request_id:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "缺少问题编号"}
        if not isinstance(text, str) or not text.strip():
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "答复为空"}
        if len(text) > delivery.MAX_CHARS:
            return HTTPStatus.BAD_REQUEST, {
                "ok": False,
                "message": f"答复过长（至多 {delivery.MAX_CHARS} 个字符）",
            }
        if not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "缺少或无效的 command_id"}
        if not isinstance(late, bool):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "late 应为布尔值"}
        with self._deliver_lock:
            seen = self._answers.get(command_id)
            if seen is not None and (seen["task_id"], seen["request_id"], seen["text"]) != (
                task_id,
                request_id,
                text,
            ):
                return HTTPStatus.CONFLICT, {
                    "ok": False,
                    "code": "command_reused",
                    "message": "同一个 command_id 已用于另一次答复",
                }
            ledger, config = self.ledger()
            with words.using_config(config):
                with ledger.view() as conn:
                    try:
                        # The question as it stands; whether the words may go out is asked last, so
                        # a retry or an answer given elsewhere is told as such (review r2 F6).
                        found = answering.question(conn, task_id, request_id)
                    except answering.Refused as refused:
                        return HTTPStatus.CONFLICT, {
                            "ok": False,
                            "code": refused.code,
                            "message": refused.message,
                            **refused.details,
                        }
                    already = answering.received(conn, found, text)
                    if seen is not None or already is not None:
                        # A retry, or these words already reached the session: never twice. After an
                        # unknown write the same answer is not written again either: the ledger only
                        # shows it once the hook ran, so its absence proves nothing (review F2); the
                        # user sends again as a new answer if the session never got it.
                        self._remember(command_id, task_id, request_id, text)
                        state = answering.progress(conn, task_id, request_id, text)
                        unconfirmed = seen is not None and seen["state"] == "unknown"
                        return HTTPStatus.OK, {
                            "ok": True,
                            "duplicate": True,
                            **({"unconfirmed": True} if unconfirmed and already is None else {}),
                            **state,
                        }
                    if found.status != "pending" and not late:
                        return HTTPStatus.CONFLICT, {
                            "ok": False,
                            "code": "answered",
                            "message": "这个问题已经有答复",
                            "effective": answering.effective(found.resolution),
                        }
                    try:
                        found = answering.deliverable(conn, task_id, request_id)
                    except answering.Refused as refused:
                        return HTTPStatus.CONFLICT, {
                            "ok": False,
                            "code": refused.code,
                            "message": refused.message,
                            **refused.details,
                        }
                # The tag names the question, so the hook never ties the words to another one,
                # however the question moves on before the session reads them (review r2–r3 F1).
                outcome = delivery.session_inbox().deliver(
                    found.session_ref, dashboard_tagged(request_id, text), self.sessions_dir
                )
                if outcome.state in ("written", "unknown"):
                    self._remember(command_id, task_id, request_id, text, outcome.state)
        if outcome.state == "written":
            print(f"tsw status: 已把 {request_id} 的答复发到 {task_id} 的 worker 会话", flush=True)
            return HTTPStatus.OK, {"ok": True, "state": "sent", "late": found.status != "pending"}
        status = HTTPStatus.BAD_GATEWAY if outcome.state == "unknown" else HTTPStatus.CONFLICT
        return status, {"ok": False, "code": outcome.state, "message": outcome.detail}

    def _remember(
        self, command_id: str, task_id: str, request_id: str, text: str, state: str = "sent"
    ) -> None:
        """What the page sent under this command_id, so a retry is never written again and the
        page can follow it; an earlier ``unknown`` stays unknown."""
        known = self._answers.get(command_id)
        if known is None and len(self._answers) >= REMEMBERED_COMMANDS:
            self._answers.pop(next(iter(self._answers)))
        self._answers[command_id] = {
            "task_id": task_id,
            "request_id": request_id,
            "text": text,
            "state": known["state"] if known is not None else state,
        }

    def spares(self) -> dict[str, Any]:
        """``GET /api/spares``: the spare pool as the 「新建任务」 dialog shows it (read-only)."""
        ledger, config = self.ledger()
        with words.using_config(config):
            return {"ok": True, **new_task.pool_status(ledger, config, self.sessions_dir)}

    def new_task(self, body: Mapping[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        """``POST /api/tasks/new``: send the user's request to the orchestrator (DN026)."""
        ledger, config = self.ledger()
        with words.using_config(config):
            status, result = self.requests.send(ledger, config, body, self.sessions_dir)
        return HTTPStatus(status), result

    def answer_status(self, task_id: str, query: str) -> dict[str, Any]:
        """How far a delivered answer has come (``GET /api/tasks/<task>/answer``), read from the
        ledger: sent, received by the worker's session, registered."""
        params = parse_qs(query)
        request_id = params.get("request_id", [""])[0]
        seen = self._answers.get(params.get("command_id", [""])[0])
        if seen is None or (seen["task_id"], seen["request_id"]) != (task_id, request_id):
            return {"ok": False, "state": "unknown_command", "message": "没有这次答复的记录"}
        ledger, _ = self.ledger()
        with ledger.view() as conn:
            return {"ok": True, **answering.progress(conn, task_id, request_id, seen["text"])}


_REFUSED = object()  # a request body that was not read: the response is already sent


def _handler(app: StatusApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = KEEPALIVE_TIMEOUT
        server_version = "tsw-status"
        sys_version = ""

        def handle(self) -> None:
            try:
                super().handle()
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
                return

        def log_message(self, format: str, *args: Any) -> None:
            return  # quiet: the terminal shows only the address and errors

        # ------------------------------------------------------------ admission

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in (f"127.0.0.1:{app.port}", f"localhost:{app.port}")

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return origin is None or origin.lower() in (
                f"http://127.0.0.1:{app.port}",
                f"http://localhost:{app.port}",
            )

        def _cookie_token(self) -> str | None:
            """The browser's token from its cookie, when it signs in."""
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie") or "")
            except CookieError:  # a malformed cookie header is just not admitted
                return None
            morsel = cookie.get(f"{COOKIE}_{app.port}")
            return morsel.value if morsel is not None and app.admits(morsel.value) else None

        # ------------------------------------------------------------ responses

        def _send(
            self,
            status: HTTPStatus,
            body: bytes,
            content_type: str,
            extra: dict[str, str] | None = None,
            *,
            cache_control: str = "no-store",
            close: bool = False,
            compress: bool = True,
            precompressed: bytes | None = None,
        ) -> None:
            headers = dict(extra or {})
            if compress and _compressible(content_type):
                headers.setdefault("Vary", "Accept-Encoding")
                if _accepts_gzip(self.headers.get("Accept-Encoding")):
                    if precompressed is not None:
                        body = precompressed
                        headers["Content-Encoding"] = "gzip"
                    elif len(body) >= GZIP_MIN_BYTES:
                        body = gzip.compress(body, compresslevel=GZIP_LEVEL)
                        headers["Content-Encoding"] = "gzip"
            if close:
                self.close_connection = True
                headers["Connection"] = "close"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            # same-origin, not no-referrer: behind the workdeck gateway, App Service's built-in
            # authentication refuses a cookie-authenticated POST without a Referer (T333). Other
            # sites still get none, and the address carries no token after the first visit.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _not_modified(
            self,
            etag: str,
            cache_control: str,
            extra: dict[str, str] | None = None,
        ) -> None:
            headers = {"ETag": etag, "Vary": "Accept-Encoding", **(extra or {})}
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()

        def _text(self, status: HTTPStatus, text: str, *, close: bool = False) -> None:
            self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8", close=close)

        def _json(
            self,
            status: HTTPStatus,
            value: dict[str, Any],
            *,
            extra: dict[str, str] | None = None,
            cache_control: str = "no-store",
            close: bool = False,
        ) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self._send(
                status,
                body,
                "application/json; charset=utf-8",
                extra,
                cache_control=cache_control,
                close=close,
            )

        # ------------------------------------------------------------ GET

        def do_GET(self) -> None:
            if not self._host_ok():
                self._text(HTTPStatus.FORBIDDEN, "只接受本机地址的访问", close=True)
                return
            url = urlsplit(self.path)
            if url.path == HEALTH_PATH and app.health is not None:
                self._json(HTTPStatus.OK, app.health)
                return
            if url.path == workdeck.WELL_KNOWN_PATH:
                # Token-free like /healthz: `workdeck plugin add` reads it before any sign-in. It
                # holds local paths only, no token and no ledger data (DN018 §3, T309).
                self._json(HTTPStatus.OK, app.workdeck_manifest())
                return
            static = status_assets.asset(url.path)
            if static is not None:
                # Fingerprinted product CSS/JS (DN022 §13.2): no ledger data, token-free, immutable.
                cache_control = "public, max-age=31536000, immutable"
                if _etag_matches(self.headers.get("If-None-Match"), static.etag):
                    self._not_modified(static.etag, cache_control)
                    return
                self._send(
                    HTTPStatus.OK,
                    static.body,
                    static.content_type,
                    {"ETag": static.etag},
                    cache_control=cache_control,
                    precompressed=static.gzip_body,
                )
                return
            found = pwa.asset(url.path)
            if found is not None:
                # Token-free too: the home-screen manifest and the icons are the product's own
                # static files, no ledger data (DN023, T355; cached per DN022 §13.2).
                body, content_type = found
                etag = pwa.asset_etag(body)
                cache_control = "public, max-age=86400"
                if _etag_matches(self.headers.get("If-None-Match"), etag):
                    self._not_modified(etag, cache_control)
                    return
                self._send(
                    HTTPStatus.OK,
                    body,
                    content_type,
                    {"ETag": etag},
                    cache_control=cache_control,
                )
                return
            query = parse_qsl(url.query, keep_blank_values=True)
            presented = [value for key, value in query if key == "token"]
            if presented:
                # Any page opened with a token parameter signs in and drops every one of them from
                # the address, so none stays where the same-origin Referer would carry it (T333).
                given = next((value for value in presented if app.admits(value)), None)
                if given is None:
                    self._text(HTTPStatus.FORBIDDEN, "令牌无效：请打开 tsw status serve 输出的地址")
                    return
                cookie = f"{COOKIE}_{app.port}={given}; HttpOnly; SameSite=Strict; Path=/"
                if app.cookie_max_age:
                    cookie += f"; Max-Age={app.cookie_max_age}"
                self._send(
                    HTTPStatus.SEE_OTHER,
                    b"",
                    "text/plain; charset=utf-8",
                    {"Location": without_token(url.path, query), "Set-Cookie": cookie},
                )
                return
            token = self._cookie_token()
            if token is None:
                self._text(
                    HTTPStatus.FORBIDDEN,
                    "需要令牌：请打开运行 tsw status serve 的终端中输出的地址"
                    "（常驻服务：在终端运行 tsw dashboard open）",
                )
                return
            inm = self.headers.get("If-None-Match")
            if url.path == workdeck_metrics.METRICS_PATH:
                # The portal's daemon asks with the proxy's cookie, like /workdeck/labels: counts
                # only, no header token (DN018 §2a, T427).
                try:
                    text = app.metrics()
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取投影（{type(exc).__name__}）"},
                    )
                    return
                self._send(HTTPStatus.OK, text.encode("utf-8"), workdeck_metrics.CONTENT_TYPE)
                return
            if url.path == "/":
                self._serve_cached_html(lambda: app.page_response(token, inm))
                return
            if url.path == "/preferences":
                self._serve_cached_html(
                    lambda: app.preferences_page_response(url.query, token, inm)
                )
                return
            if url.path == "/api/version":
                try:
                    info = app.board_version(token)
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                    )
                    return
                self._json(HTTPStatus.OK, info)
                return
            if url.path == "/api/flow":
                self._serve_cached_json(lambda: app.flow_response(url.query, inm))
                return
            if url.path == "/api/board/search":
                self._serve_cached_json(lambda: app.search_response(url.query, inm))
                return
            parts = url.path.split("/")
            if url.path == "/api/spares":
                # Read-only, like the page (DN026「新建任务」).
                try:
                    pool = app.spares()
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                    )
                    return
                self._json(HTTPStatus.OK, pool)
                return
            if len(parts) == 5 and parts[1:3] == ["api", "tasks"] and parts[4] == "brief":
                try:
                    payload, etag, exists = app.brief_response(unquote(parts[3]), inm)
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                    )
                    return
                if not exists:
                    self._json(HTTPStatus.NOT_FOUND, {"ok": False, "message": "没有这个任务"})
                    return
                if payload is None:
                    self._not_modified(etag, "private, no-cache")
                    return
                self._json(
                    HTTPStatus.OK, payload, extra={"ETag": etag}, cache_control="private, no-cache"
                )
                return
            if len(parts) == 5 and parts[1:3] == ["api", "tasks"] and parts[4] == "answer":
                # Read-only: the cookie and Host admit it, like the page itself (T357).
                try:
                    state = app.answer_status(unquote(parts[3]), url.query)
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                    )
                    return
                self._json(HTTPStatus.OK, state)
                return
            if len(parts) == 5 and parts[1:3] == ["api", "tasks"] and parts[4] == "follow-ups":
                # Read-only, like the page: what the 验收对话框 lists (T376).
                try:
                    listed = app.follow_ups(unquote(parts[3]))
                except (TswError, sqlite3.Error, OSError) as exc:
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                    )
                    return
                found = HTTPStatus.OK if listed.get("ok") else HTTPStatus.NOT_FOUND
                self._json(found, listed)
                return
            if len(parts) == 3 and parts[1] == "tasks" and parts[2]:
                self._serve_task(unquote(parts[2]), token, inm)
                return
            self._serve_file(unquote(url.path), parse_qs(url.query).get("view", [""])[0])

        def _serve_cached_html(self, produce: Callable[[], tuple[str | None, str]]) -> None:
            try:
                body, etag = produce()
            except TswError as exc:
                self._text(HTTPStatus.SERVICE_UNAVAILABLE, f"错误 [{exc.code.value}] {exc.message}")
                return
            vary = {"Vary": "Accept-Encoding, Cookie"}
            if body is None:
                self._not_modified(etag, "private, no-cache", vary)
                return
            self._send(
                HTTPStatus.OK,
                body.encode("utf-8"),
                "text/html; charset=utf-8",
                {"ETag": etag, **vary},
                cache_control="private, no-cache",
            )

        def _serve_cached_json(
            self, produce: Callable[[], tuple[dict[str, Any] | None, str]]
        ) -> None:
            try:
                payload, etag = produce()
            except (TswError, sqlite3.Error, OSError) as exc:
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"},
                )
                return
            if payload is None:
                self._not_modified(etag, "private, no-cache")
                return
            self._json(
                HTTPStatus.OK, payload, extra={"ETag": etag}, cache_control="private, no-cache"
            )

        def _serve_task(self, task_id: str, token: str, inm: str | None) -> None:
            try:
                found, page, etag = app.task_page_response(task_id, token, inm)
            except TswError as exc:
                self._text(HTTPStatus.SERVICE_UNAVAILABLE, f"错误 [{exc.code.value}] {exc.message}")
                return
            vary = {"Vary": "Accept-Encoding, Cookie"}
            if found and page is None:
                self._not_modified(etag, "private, no-cache", vary)
                return
            assert page is not None
            status = HTTPStatus.OK if found else HTTPStatus.NOT_FOUND
            extra = {"ETag": etag, **vary} if etag else vary
            cache_control = "private, no-cache" if found and etag else "no-store"
            self._send(
                status,
                page.encode("utf-8"),
                "text/html; charset=utf-8",
                extra,
                cache_control=cache_control,
            )

        def _serve_file(self, path: str, view: str = "") -> None:
            if path.startswith(f"/{WORK_DIR}/"):
                try:
                    found, why = app.work_file(path[1:])
                except TswError as exc:
                    self._text(
                        HTTPStatus.SERVICE_UNAVAILABLE, f"错误 [{exc.code.value}] {exc.message}"
                    )
                    return
                if found is None:
                    self._text(HTTPStatus.NOT_FOUND, why)
                    return
                self._send_file(found, view, PurePosixPath(path).name, is_work=True)
                return
            parts = [p for p in path.split("/") if p]
            if not parts or parts[0] not in SERVED_DIRS or any(p in ("..", ".") for p in parts):
                self._text(HTTPStatus.NOT_FOUND, "没有这个页面")
                return
            root = app.home.root.resolve()
            target = root.joinpath(*parts).resolve()
            if not target.is_relative_to(root / parts[0]) or not target.is_file():
                self._text(HTTPStatus.NOT_FOUND, "没有这个文件")
                return
            self._send_file(target, view, parts[-1], is_work=False)

        def _send_file(self, target: Path, view: str, name: str, *, is_work: bool = False) -> None:
            """A file of the data directory, read-only, under the documents' CSP; its type follows
            the ``name`` asked for, not the file a link leads to."""
            st = target.stat()
            cache_control = "private, no-cache" if is_work else "private, max-age=300"
            suffix = PurePosixPath(name).suffix.lower()
            markdown = suffix == ".md"
            if markdown:
                mode = "html" if view == "html" else "raw" if view == "raw" else "page"
            else:
                mode = "file"
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}-{mode}"'
            extra = {"Content-Security-Policy": SERVED_CSP, "ETag": etag}
            if _etag_matches(self.headers.get("If-None-Match"), etag):
                self._not_modified(etag, cache_control, {"Content-Security-Policy": SERVED_CSP})
                return
            if markdown and view == "html":
                # The page's document dialog (DN022 §10, T278): the file rendered, escaped.
                source = target.read_bytes().decode("utf-8", errors="replace")
                body = (
                    render_markdown(source)
                    if len(source) <= MAX_SOURCE_CHARS
                    else f'<p class="none">文件过大（{len(source)} 个字符），请打开原文。</p>'
                )
                self._send(
                    HTTPStatus.OK,
                    body.encode("utf-8"),
                    "text/html; charset=utf-8",
                    extra,
                    cache_control=cache_control,
                )
                return
            if markdown and view != "raw":
                # Opened directly (a new tab, a link from workdeck): the rendered page, with its
                # relative images (DN022 §10 "Markdown 弹框" item 7, T368).
                source = target.read_bytes().decode("utf-8", errors="replace")
                page = render_page(source, PurePosixPath(name).name)
                self._send(
                    HTTPStatus.OK,
                    page.encode("utf-8"),
                    "text/html; charset=utf-8",
                    extra,
                    cache_control=cache_control,
                )
                return
            # ?view=raw Markdown, text files, and non-asset JS files (defense-in-depth, DN022 §13.2)
            # are served as text/plain (with nosniff), never executable JS MIME.
            plain = markdown or suffix in (".txt", ".log") or suffix in _NON_ASSET_JS_SUFFIXES
            kind = "text/plain" if plain else mimetypes.guess_type(name)[0]
            kind = kind or "application/octet-stream"
            if kind.startswith("text/") or kind in ("application/json", "application/xml"):
                kind += "; charset=utf-8"
            self._send(
                HTTPStatus.OK,
                target.read_bytes(),
                kind,
                extra,
                cache_control=cache_control,
            )

        # ------------------------------------------------------------ POST

        def do_POST(self) -> None:
            if not (self._host_ok() and self._origin_ok()):
                self._json(
                    HTTPStatus.FORBIDDEN, {"ok": False, "message": "只接受本页面的请求"}, close=True
                )
                return
            if urlsplit(self.path).path == LABELS_PATH:
                self._labels()
                return
            if app.updating:
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "message": app.updating, "reason": "updating"},
                    close=True,
                )
                return
            given = unmask_token(self.headers.get(TOKEN_HEADER) or "")
            token = self._cookie_token()
            if token is None or not hmac.compare_digest(given, token):
                # A page opened before this Dashboard (re)started carries the old page token
                # (DN032 T6): the page offers a reload instead of a plain failure.
                self._json(
                    HTTPStatus.FORBIDDEN,
                    {
                        "ok": False,
                        "message": "令牌无效：Dashboard 可能已重启，请刷新页面",
                        "reason": TOKEN_INVALID,
                    },
                    close=True,
                )
                return
            parts = [p for p in urlsplit(self.path).path.split("/") if p]
            task = len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] in direct.ACTIONS
            reply = len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "answer"
            # /api/preferences/record and /api/preferences/<ref>/revoke (DN044 §2, T290)
            record = parts == ["api", "preferences", "record"]
            revoke = (
                len(parts) == 4 and parts[:2] == ["api", "preferences"] and parts[3] == "revoke"
            )
            started = parts == ["api", "tasks", "new"]
            if not (task or reply or record or revoke or started):
                self._json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "message": "没有这个操作"}, close=True
                )
                return
            body = self._json_body(MAX_BODY)
            if body is _REFUSED:
                return
            if not isinstance(body, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请求体应为 JSON 对象"})
                return
            if started:
                try:
                    status, result = app.new_task(body)  # pyright: ignore[reportUnknownArgumentType]
                except TswError as exc:
                    status = HTTPStatus.CONFLICT
                    result = {"ok": False, "code": exc.code.value, "message": exc.message}
                except (sqlite3.Error, OSError) as exc:
                    status = HTTPStatus.SERVICE_UNAVAILABLE
                    result = {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"}
                self._json(status, result)
                return
            if reply:
                try:
                    status, result = app.answer(unquote(parts[2]), body)  # pyright: ignore[reportUnknownArgumentType]
                except (TswError, sqlite3.Error, OSError) as exc:
                    status = HTTPStatus.SERVICE_UNAVAILABLE
                    result = {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"}
                self._json(status, result)
                return
            if not task:
                self._preference(
                    "record" if record else "revoke",
                    None if record else unquote(parts[2]),
                    body,  # pyright: ignore[reportUnknownArgumentType]
                )
                return
            task_id, action = unquote(parts[2]), parts[3]
            if action == "accept" and "command_id" in body:
                # The 验收对话框 (DN024, T376); a body without it is the plain accept.
                try:
                    status, result = app.accept_with(task_id, body)  # pyright: ignore[reportUnknownArgumentType]
                except TswError as exc:
                    status = HTTPStatus.CONFLICT
                    result = {"ok": False, "code": exc.code.value, "message": exc.message}
                except (sqlite3.Error, OSError) as exc:
                    status = HTTPStatus.SERVICE_UNAVAILABLE
                    result = {"ok": False, "message": f"无法读取账本（{type(exc).__name__}）"}
                if status == HTTPStatus.OK and not result.get("duplicate"):
                    print(f"tsw status: {task_id} 已验收（验收对话框）", flush=True)
                self._json(status, result)
                return
            try:
                result = app.act(task_id, action, body)  # pyright: ignore[reportUnknownArgumentType]
            except TswError as exc:
                self._json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "code": exc.code.value, "message": exc.message, **exc.details},
                )
                return
            print(
                f"tsw status: {result['task_id']} 已{direct.ACTIONS[action][2]}"
                f"（账本序号 {result['sequence']}）",
                flush=True,
            )
            self._json(HTTPStatus.OK, {"ok": True, **result})

        def _json_body(self, limit: int) -> Any:
            """The request's JSON body, or ``_REFUSED`` after answering why it is not read."""
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self._json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"ok": False, "message": "需要 JSON"},
                    close=True,
                )
                return _REFUSED
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if not 0 <= length <= limit:
                self._json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请求体过大或无效"}, close=True
                )
                return _REFUSED
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return None

        def _labels(self) -> None:
            """``POST /workdeck/labels`` (DN018 §2, T297): the page's cookie and ``Host``
            (checked by the caller with ``Origin``), no header token: it only reads."""
            if self._cookie_token() is None:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "message": "令牌无效"}, close=True)
                return
            body = self._json_body(MAX_LABELS_BODY)
            if body is _REFUSED:
                return
            try:
                result = app.labels(body)
            except TswError as exc:
                status = (
                    HTTPStatus.BAD_REQUEST
                    if exc.details.get("reason") == "invalid_input"
                    else HTTPStatus.SERVICE_UNAVAILABLE
                )
                self._json(status, {"ok": False, "code": exc.code.value, "message": exc.message})
                return
            except (sqlite3.Error, OSError) as exc:
                # An unreadable projection: the portal keeps its last labels (no local paths).
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "message": f"无法读取投影（{type(exc).__name__}）"},
                )
                return
            self._json(HTTPStatus.OK, result)

        def _preference(self, action: str, ref: str | None, body: dict[str, Any]) -> None:
            try:
                result = app.preference(action, ref, body)
            except TswError as exc:
                self._json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "code": exc.code.value, "message": exc.message, **exc.details},
                )
                return
            done = "已记录" if action == "record" else "已撤销"
            print(
                f"tsw status: 长期偏好 {result['ref']} {done}（账本序号 {result['sequence']}）",
                flush=True,
            )
            self._json(HTTPStatus.OK, {"ok": True, **result})

    return Handler


class _Server(ThreadingHTTPServer):
    """Closes each connection only after reading what the client still sends: a request refused
    before its body is read (a foreign origin, no token, a body too large) leaves the body
    unread, and closing a socket with unread data resets the connection on Windows, so the
    client lost the answer (ConnectionAbortedError 10053). Reading stops at the client's close,
    ``LINGER_SECONDS`` after the answer in all, or after ``LINGER_BYTES``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._active_lock = threading.Lock()
        self._active: set[socket.socket] = set()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        sock: socket.socket = request
        with self._active_lock:
            self._active.add(sock)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_lock:
                self._active.discard(sock)

    def server_close(self) -> None:
        with self._active_lock:
            sockets = list(self._active)
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        super().server_close()

    def shutdown_request(self, request: Any) -> None:
        sock: socket.socket = request
        deadline = time.monotonic() + LINGER_SECONDS
        try:
            sock.shutdown(socket.SHUT_WR)  # the answer is complete; the client may close
            read = 0
            while read < LINGER_BYTES:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                sock.settimeout(left)
                chunk = sock.recv(65536)
                if not chunk:
                    break
                read += len(chunk)
        except OSError:
            pass
        self.close_request(request)


def make_server(app: StatusApp, port: int = 0) -> ThreadingHTTPServer:
    server = _Server(("127.0.0.1", port), _handler(app))
    server.daemon_threads = True
    app.port = int(server.server_address[1])
    return server


def _outdated_seconds() -> float:
    try:
        return float(os.environ.get(OUTDATED_CHECK_ENV) or OUTDATED_CHECK_SECONDS)
    except ValueError:
        return OUTDATED_CHECK_SECONDS


def outdated(home: Home) -> int | None:
    """The projection's reducer version when it is newer than this code's: the projection was
    rebuilt by a newer tsw, so this process can read nothing (DN032 T7); else None."""
    found = stored_version(home.cache_dir / "state.sqlite")
    return found if found is not None and found > REDUCER_VERSION else None


def _watch_outdated(home: Home, server: ThreadingHTTPServer, seconds: float) -> None:
    """End the server once the projection is newer than this code (T7): workdeck starts the
    Dashboard again on the product checkout's current code (it said so in the environment)."""
    while True:
        time.sleep(seconds)
        found = outdated(home)
        if found is not None:
            print(
                f"投影已由新版本的 tsw 重建（归约版本 {found}，本进程 {REDUCER_VERSION}）："
                "退出，由 workdeck 用当前代码重新启动",
                flush=True,
            )
            server.shutdown()
            return


def serve_status(
    home: Home,
    *,
    port: int = 0,
    open_browser: bool = True,
    health: Mapping[str, Any] | None = None,
    respawned: bool = False,
) -> None:
    """Run the Dashboard app until Ctrl+C.

    ``health`` is served at ``/healthz`` (DN032 T1: which commit this process runs).
    ``respawned``: whoever started it starts it again when it exits (workdeck, T7), so it ends
    itself once a newer tsw has rebuilt the projection.
    """
    words.adopt_config(load_config(home))
    app = StatusApp(home, health=health)
    server = make_server(app, port)
    url = f"http://127.0.0.1:{app.port}/?token={app.token}"
    print(f"TaskSteward Dashboard：{url}", flush=True)
    print("这个地址带本次启动的令牌，只给你自己用；按 Ctrl+C 停止。", flush=True)
    if open_browser:
        webbrowser.open(url)
    if respawned:
        threading.Thread(
            target=_watch_outdated,
            args=(home, server, _outdated_seconds()),
            name="tsw-outdated",
            daemon=True,
        ).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已停止", file=sys.stderr)
    finally:
        server.server_close()


def serve_hosted(
    home: Home,
    *,
    verify: Callable[[str], bool],
    port: int,
    commit: str | None,
    key: str,
    cookie_max_age: int,
    watch: Callable[[StatusApp, ThreadingHTTPServer], object] | None = None,
) -> None:
    """Run the hosted Dashboard service (``tsw dashboard service``) until it is ended. ``watch``
    starts the update on closing Claude app (DN033): it may end the server, and the
    service then exits for Task Scheduler to start it on the new code."""
    health = {
        "service": "tsw-dashboard",
        "commit": commit,
        "home_key": key,
        "started_at": utc_now(),
    }
    words.adopt_config(load_config(home))
    app = StatusApp(home, cookie_max_age=cookie_max_age, health=health, verify=verify)
    server = make_server(app, port)
    print(f"TaskSteward Dashboard 服务：http://127.0.0.1:{app.port}/（{utc_now()}）", flush=True)
    if watch is not None:
        watch(app, server)
    try:
        server.serve_forever()
    finally:
        server.server_close()
