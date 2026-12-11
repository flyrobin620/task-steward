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
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit

from tsw import direct
from tsw.config import load_config
from tsw.context.index import index_path, read_card
from tsw.errors import TswError, rejected
from tsw.events import Event, utc_now
from tsw.home import Home
from tsw.host import accept_dialog, delivery, new_task, pwa, workdeck, workdeck_metrics
from tsw.host import answer as answering
from tsw.host.markdown import MAX_SOURCE_CHARS, render_markdown, render_page
from tsw.host.preference_view import parse_filter, render_preferences
from tsw.host.session_labels import LABELS_PATH, MAX_LABELS_BODY, answer, requested_ids
from tsw.host.status import AppView, Revision, render, work_parts
from tsw.host.task_view import card_state, not_found, render_task, timeline
from tsw.host.version import REPO_ROOT
from tsw.ledger import Ledger
from tsw.machine.ask_user import dashboard_tagged
from tsw.plugins import words
from tsw.projection import REDUCER_VERSION, stored_version
from tsw.storage.fs import FsStorage

HEALTH_PATH = "/healthz"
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


def history(events: Iterable[Event]) -> dict[str, list[Revision]]:
    """Every revision of every task's requirement, oldest first, read from the ledger.

    A revision starts with the registration or an import (DN005: the imported revision is where
    the history here begins), a requirement change (with the user's words) or a rejection (T23:
    the requirement stays, the user's reason is recorded). A renumbered task (``task.renumbered``)
    takes its history to the new number; the old number starts afresh if it is used again.
    """
    out: dict[str, list[Revision]] = {}
    for event in events:
        data: Mapping[str, Any] = event.data
        task_id = event.task_id
        if task_id is None:
            continue
        if event.type == "task.renumbered":
            out[str(data["to"])] = out.pop(str(data["from"]), [])
            continue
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
            continue
        past.append(Revision(revision, event.time, how, goal, acceptance, words))
    return {task_id: past for task_id, past in out.items() if past}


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

    def page(self, token: str | None = None) -> str:
        """The board; ``token`` is the requesting browser's, which its buttons send back."""
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            actions: dict[str, tuple[tuple[str, ...], str | None]] = {}
            for row in conn.execute("SELECT * FROM tasks"):
                found = direct.availability(conn, row)
                actions[str(row["task_id"])] = (found.actions, found.cancel_blocked)
            past = history(ledger.storage.read(since=0))
            spares = new_task.available_count(conn, config, self.sessions_dir)
            view = AppView(
                token=token or self.token,
                actions=actions,
                history=past,
                spares=spares,
                spares_needed=new_task.needs_spares(config),
            )
            return render(conn, view)

    def task_page(self, task_id: str, token: str | None = None) -> tuple[bool, str]:
        """The task's view (DN022 §4); False with the not-found page when there is no task."""
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            actions: dict[str, tuple[tuple[str, ...], str | None]] = {}
            if row is not None:
                found = direct.availability(conn, row)
                actions[task_id] = (found.actions, found.cancel_blocked)
            events = list(ledger.storage.read(since=0))
            view = AppView(token=token or self.token, actions=actions, history=history(events))
            steps = timeline(events).get(task_id, [])
            # The index card is read without touching the index (DN028 §2, T278).
            card = card_state(
                conn,
                task_id,
                read_card(index_path(self.home), task_id),
                {e.sequence: e.checksum for e in events},
                max((s.sequence for s in steps), default=0),
            )
            page = render_task(conn, task_id, view, steps, card)
            if page is None:
                return False, not_found(task_id, view)
            return True, page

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

    def preferences_page(self, query: str = "", token: str | None = None) -> str:
        """The standing-preferences page (DN044 §2, T290) for the address's filter."""
        ledger, config = self.ledger()
        with words.using_config(config), ledger.view() as conn:
            view = AppView(token=token or self.token, actions={})
            return render_preferences(conn, view, parse_filter(query))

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
        server_version = "tsw-status"
        sys_version = ""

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
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            # same-origin, not no-referrer: behind the workdeck gateway, App Service's built-in
            # authentication refuses a cookie-authenticated POST without a Referer (T333). Other
            # sites still get none, and the address carries no token after the first visit.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _text(self, status: HTTPStatus, text: str) -> None:
            self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8")

        def _json(self, status: HTTPStatus, value: dict[str, Any]) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        # ------------------------------------------------------------ GET

        def do_GET(self) -> None:
            if not self._host_ok():
                self._text(HTTPStatus.FORBIDDEN, "只接受本机地址的访问")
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
            found = pwa.asset(url.path)
            if found is not None:
                # Token-free too: the home-screen manifest and the icons are the product's own
                # static files, no ledger data (DN023, T355).
                self._send(HTTPStatus.OK, *found)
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
                self._serve(lambda: app.page(token).encode("utf-8"), "text/html; charset=utf-8")
                return
            if url.path == "/preferences":
                self._serve(
                    lambda: app.preferences_page(url.query, token).encode("utf-8"),
                    "text/html; charset=utf-8",
                )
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
                self._serve_task(unquote(parts[2]), token)
                return
            self._serve_file(unquote(url.path), parse_qs(url.query).get("view", [""])[0])

        def _serve(self, produce: Callable[[], bytes], content_type: str) -> None:
            try:
                body = produce()
            except TswError as exc:
                self._text(HTTPStatus.SERVICE_UNAVAILABLE, f"错误 [{exc.code.value}] {exc.message}")
                return
            self._send(HTTPStatus.OK, body, content_type)

        def _serve_task(self, task_id: str, token: str) -> None:
            try:
                found, page = app.task_page(task_id, token)
            except TswError as exc:
                self._text(HTTPStatus.SERVICE_UNAVAILABLE, f"错误 [{exc.code.value}] {exc.message}")
                return
            status = HTTPStatus.OK if found else HTTPStatus.NOT_FOUND
            self._send(status, page.encode("utf-8"), "text/html; charset=utf-8")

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
                self._send_file(found, view, PurePosixPath(path).name)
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
            self._send_file(target, view, parts[-1])

        def _send_file(self, target: Path, view: str, name: str) -> None:
            """A file of the data directory, read-only, under the documents' CSP; its type follows
            the ``name`` asked for, not the file a link leads to."""
            extra = {"Content-Security-Policy": SERVED_CSP}
            suffix = PurePosixPath(name).suffix.lower()
            markdown = suffix == ".md"
            if markdown and view == "html":
                # The page's document dialog (DN022 §10, T278): the file rendered, escaped.
                source = target.read_bytes().decode("utf-8", errors="replace")
                body = (
                    render_markdown(source)
                    if len(source) <= MAX_SOURCE_CHARS
                    else f'<p class="none">文件过大（{len(source)} 个字符），请打开原文。</p>'
                )
                self._send(HTTPStatus.OK, body.encode("utf-8"), "text/html; charset=utf-8", extra)
                return
            if markdown and view != "raw":
                # Opened directly (a new tab, a link from workdeck): the rendered page, with its
                # relative images (DN022 §10 "Markdown 弹框" item 7, T368).
                source = target.read_bytes().decode("utf-8", errors="replace")
                page = render_page(source, PurePosixPath(name).name)
                self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8", extra)
                return
            # ?view=raw Markdown, and text files, are shown as text, not downloaded.
            plain = markdown or suffix in (".txt", ".log")
            kind = "text/plain" if plain else mimetypes.guess_type(name)[0]
            kind = kind or "application/octet-stream"
            if kind.startswith("text/") or kind in ("application/json", "application/xml"):
                kind += "; charset=utf-8"
            self._send(HTTPStatus.OK, target.read_bytes(), kind, extra)

        # ------------------------------------------------------------ POST

        def do_POST(self) -> None:
            if not (self._host_ok() and self._origin_ok()):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "message": "只接受本页面的请求"})
                return
            if urlsplit(self.path).path == LABELS_PATH:
                self._labels()
                return
            if app.updating:
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"ok": False, "message": app.updating, "reason": "updating"},
                )
                return
            given = self.headers.get(TOKEN_HEADER) or ""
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
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "message": "没有这个操作"})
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
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"ok": False, "message": "需要 JSON"})
                return _REFUSED
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if not 0 <= length <= limit:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请求体过大或无效"})
                return _REFUSED
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return None

        def _labels(self) -> None:
            """``POST /workdeck/labels`` (DN018 §2, T297): the page's cookie and ``Host``
            (checked by the caller with ``Origin``), no header token: it only reads."""
            if self._cookie_token() is None:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "message": "令牌无效"})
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
