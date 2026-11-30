"""The ``codex-app-server`` session adapter for workers (CX006 §5, §7): three MCP tools.

- ``session_launch(task_id, attempt, generation)`` (main session, after ``attempt_start``): tsw
  starts the worker's Codex thread itself, in place of Claude's ``start_session`` and
  ``attempt_reconcile`` (§5.1). The order is what makes an unknown outcome recoverable: the
  thread id goes into the recovery file ``cache/codex-launch/<session name>.json`` before
  anything can make the thread run, and a thread that never ran a turn can do nothing (§5.3). A
  retry continues from the recovery file; without one, a thread of the attempt's folder whose
  first message starts with the correlation tag ``tsw-session: <session name>`` is the one; with
  neither, no thread ever ran and a new one is started. A first turn Codex does not accept closes
  the generation (``not_created``, DN002 T09).
- ``session_send(to, message)`` (worker → the main session holding the lease, main session →
  its workers and spares): one turn delivered to another tsw session (§5.4), marked as another
  session's message (:mod:`tsw.host.session_messages`). Never sent again by tsw: an unknown
  result is reported as such.
- ``session_apply(task_id, attempt, action)`` (main session): a Codex worker thread's title or
  archive as ``attention.sessions`` asks (DN002 §5.8, §5.5), done by tsw through the app-server
  and recorded with ``session_check`` / ``session_record``; a title the user changed is left
  alone (``thread/read`` gives the current one).

Every ledger change goes through the same tools as on Claude Code (``attempt_reconcile``,
``session_check``, ``session_record``); no new event type.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tsw import lease
from tsw.config import EffectiveConfig, resolve_repository
from tsw.errors import ErrorCode, TswError, rejected
from tsw.events import utc_now
from tsw.home import Home, workdir_path
from tsw.host import session_messages
from tsw.host.codex_threads import (
    ACCEPT_SECONDS,
    CodexThreads,
    TurnFiles,
    TurnStart,
    files_of,
    prompt_of,
    queue_turn,
    start_turn,
    turn_files,
    turn_output,
    turn_state,
    wait_state,
    write_prompt,
)
from tsw.host.identity import WORKER_PHASES, Identity
from tsw.lease import require_lease
from tsw.ledger import Ledger
from tsw.machine.base import Caller, integer, text
from tsw.machine.model import attempt, row_dict, task
from tsw.machine.runner import run_tool
from tsw.plugins.catalog import CODEX_APPROVALS, PERMISSION_NAMES, SESSIONS
from tsw.roles import SESSION_TAG, worker_instructions, worker_prompt
from tsw.storage.fs import atomic_write

ADAPTER = "codex-app-server"
LAUNCH_DIR = Path("cache") / "codex-launch"
SECTION_FILE = Path("cache") / "codex-section.json"
SECTION_PREFIX = "TaskSteward · "
SEND_ROLES = ("orchestrator", "worker")
APPLY_ACTIONS = ("title", "archive")
# What the main session tells the user about a new worker thread (G6, CX006 §7.3).
OPEN_HINT = (
    "Codex app 运行中看不到其他进程新建的线程：重启 Codex app 后在侧栏分组中看到它；也可以在终端"
    "运行 codex resume {thread}，或在 workdeck 中打开（立即可见）"
)


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        found: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None  # pyright: ignore[reportUnknownVariableType]


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def permission(config: EffectiveConfig, role: str) -> tuple[str, str]:
    """A role's sandbox and approval policy on Codex (CX006 §6)."""
    mode = str(config.get(f"roles.{role}.permission_mode"))
    return PERMISSION_NAMES["codex"].get(mode, "read-only"), CODEX_APPROVALS.get(mode, "on-request")


def worker_turn(config: EffectiveConfig) -> tuple[str | None, str | None, str, str]:
    """The ``-c`` settings of a worker thread's turn: model, effort, sandbox, approval."""
    model = str(config.get("roles.worker.model") or "") or None
    effort = str(config.get("roles.worker.effort") or "") or None
    sandbox, approval = permission(config, "worker")
    return model, effort, sandbox, approval


def session_dir(
    home: Home, config: EffectiveConfig, row: Mapping[str, Any], found: Mapping[str, Any]
) -> Path:
    """Where the worker's thread works: the repository worktree ``attempt_start`` made in the
    execution directory, else the execution directory (CC006 §8)."""
    recorded = found["workdir"] or f"work/{row['task_id']}/{found['attempt']}"
    workdir = workdir_path(home, str(recorded))
    repo_id = resolve_repository(config, str(row["repo"] or ""))
    if repo_id and (workdir / repo_id).is_dir():
        return Path(os.path.realpath(workdir / repo_id))
    return Path(os.path.realpath(workdir))


class CodexSessions:
    """The three tools for one caller, over one data directory."""

    def __init__(
        self,
        home: Home,
        ledger: Ledger,
        config: EffectiveConfig,
        caller: Caller,
        env: Mapping[str, str],
        *,
        accept_seconds: float | None = None,
    ) -> None:
        self.home = home
        self.ledger = ledger
        self.config = config
        self.caller = caller
        # The processes tsw starts get the server's environment without a session of its own.
        self.env = {k: v for k, v in env.items() if k != "CLAUDE_CODE_HOST_SESSION_ID"}
        self.accept_seconds = accept_seconds

    # ------------------------------------------------------------------ shared

    def _require_codex(self) -> None:
        host = self.config.get("plugins.host_integration")
        adapter = str(self.config.get("roles.worker.session"))
        caps = SESSIONS.get(adapter)
        if host != "codex" or caps is None or caps.execution != "direct" or not caps.interactive:
            raise TswError(
                ErrorCode.UNSUPPORTED,
                "只有主宿主为 codex、worker 会话适配器为 direct 且 interactive 时才能用这个工具"
                "（CX006 §5）",
                reason="unsupported",
                host_integration=host,
                adapter=adapter,
            )

    def _require_lease(self) -> None:
        """The calling main session holds the valid scheduling lease on this machine (G-LEASE),
        checked before anything reaches Codex (T371 review r1 F2)."""
        with self.ledger.view() as conn:
            require_lease(conn, str(self.caller.session_id or ""), self.caller.machine, utc_now())

    def _threads(self, cwd: Path) -> CodexThreads:
        return CodexThreads(cwd=str(cwd), env=self.env)

    def _permission(self, role: str) -> tuple[str, str]:
        return permission(self.config, role)

    def _session_dir(self, row: Mapping[str, Any], found: Mapping[str, Any]) -> Path:
        return session_dir(self.home, self.config, row, found)

    # ------------------------------------------------------------------ session_launch

    def _recovery(self, name: str) -> Path:
        return self.home.root / LAUNCH_DIR / f"{_safe(name)}.json"

    def _find_tagged(self, cwd: Path, name: str) -> str | None:
        """A thread of ``cwd`` whose first message carries this generation's tag (§5.3)."""
        tag = f"{SESSION_TAG}{name}"
        with self._threads(cwd) as threads:
            for found in threads.listed_in(cwd):
                lines = str(found.get("preview") or "").strip().splitlines()
                if lines and lines[0].strip() == tag:
                    return str(found["id"])
        return None

    def _section(self, threads: CodexThreads, thread_id: str) -> dict[str, Any]:
        """Move the new thread into the data directory's sidebar section (§7.1)."""
        path = self.home.root / SECTION_FILE
        kept = _read_json(path) or {}
        name = SECTION_PREFIX + self.home.root.name
        known = str(kept["id"]) if kept.get("id") and kept.get("name") == name else None
        section, created = threads.section(name, known)
        if created or section != known:
            _write_json(path, {"id": section, "name": name})
        try:
            threads.move(thread_id, section)
        except TswError:
            if created:
                raise
            # Deleted by the user since: make it again (§7.1).
            section, _ = threads.section(name, None)
            _write_json(path, {"id": section, "name": name})
            threads.move(thread_id, section)
        return {"section": section, "created": created}

    def launch(self, args: Mapping[str, Any]) -> dict[str, Any]:
        task_id = text(args, "task_id")
        attempt_id = text(args, "attempt")
        generation = integer(args, "generation", minimum=1)
        self._require_codex()
        self._require_lease()
        with self.ledger.view() as conn:
            row = task(conn, task_id)
            found = attempt(conn, task_id, attempt_id)
            titled = row_dict(
                conn.execute(
                    "SELECT known FROM session_titles WHERE task_id = ? AND attempt = ?",
                    (task_id, attempt_id),
                ).fetchone()
            )
        if found is None:
            raise rejected("attempt 不存在", reason="invalid_attempt")
        name = str(found["session_name"] or "")
        path = self._recovery(name)
        record = _read_json(path) if name else None
        if record is not None and (
            record.get("generation") != generation or record.get("task_id") != task_id
        ):
            record = None
        current = int(found["generation"] or 0) == generation and bool(found["generation_valid"])
        if not current or found["phase"] != "starting":
            if record is not None and found["session_ref"] == record.get("thread_id"):
                # A retry after the thread was recorded: nothing more to do.
                return self._result(record, found, "already")
            if (
                record is None
                and found["session_ref"]
                and int(found["generation"] or 0) == generation
                and found["phase"] in WORKER_PHASES
            ):
                # Recorded, and the recovery file is gone since: the ledger says which thread.
                kept = self._new_record(
                    task_id, attempt_id, generation, name, str(found["session_ref"]), name
                )
                return self._result(kept, found, "already")
            raise rejected(
                "只能为当前有效代次、处于 starting 的 attempt 启动会话（先 attempt_start）",
                reason="invalid_attempt",
                phase=found["phase"],
                generation=found["generation"],
            )
        cwd = self._session_dir(row, found)
        title = str((titled or {}).get("known") or name)
        purpose = str(found["purpose"] or "dispatch")
        model = str(self.config.get("roles.worker.model") or "") or None
        effort = str(self.config.get("roles.worker.effort") or "") or None
        sandbox, approval = self._permission("worker")
        if record is None:
            tagged = self._find_tagged(cwd, name)
            if tagged is not None:
                record = self._new_record(task_id, attempt_id, generation, name, tagged, title)
                record["turn"] = {"via": "found", "accepted": True}
                _write_json(path, record)
        notes: dict[str, Any] = {}
        if record is None:
            with self._threads(cwd) as threads:
                thread_id = threads.create(cwd=cwd, model=model, sandbox=sandbox, approval=approval)
                # Before anything can make the thread run (§5.1 step 4).
                record = self._new_record(task_id, attempt_id, generation, name, thread_id, title)
                _write_json(path, record)
                try:
                    threads.set_name(thread_id, title)
                except TswError as exc:
                    notes["name"] = exc.message
                try:
                    notes["section"] = self._section(threads, thread_id)
                except TswError as exc:
                    notes["section"] = {"error": exc.message}
        thread_id = str(record["thread_id"])
        turn: dict[str, Any] = dict(record.get("turn") or {})
        if not turn.get("accepted"):
            instructions, _ = worker_instructions(self.home.root, "codex")
            prompt = worker_prompt(instructions, task_id, attempt_id, purpose, name)
            started = self._first_turn(
                path, record, cwd, prompt, (model, effort, sandbox, approval)
            )
            if started.unknown:
                # It may have been delivered: never again, and the generation stays (F4).
                return self._unknown(record, found, started)
            if not started.accepted:
                return self._not_created(path, record, generation, started)
            record["turn"] = started.receipt()
            _write_json(path, record)
        receipt = {"thread_id": thread_id, **dict(record["turn"])}
        out = run_tool(
            self.ledger,
            self.config,
            self.caller,
            "attempt_reconcile",
            {
                "task_id": task_id,
                "attempt": attempt_id,
                "generation": generation,
                "outcome": "created",
                "session_ref": thread_id,
                "brief_delivered": purpose == "dispatch",
                "receipt": receipt,
                "command_id": f"session_launch-{_safe(name)}-created",
            },
        )
        result = self._result(record, found, "launched")
        events: list[dict[str, Any]] = list(out.get("events") or [])
        result["events"] = events
        result["recorded"] = str(events[-1].get("type")) if events else None
        if notes:
            result["notes"] = notes
        return result

    def _first_turn(
        self,
        path: Path,
        record: dict[str, Any],
        cwd: Path,
        prompt: str,
        settings: tuple[str | None, str | None, str, str],
    ) -> TurnStart:
        """Deliver the first turn once (T371 review r1 F1).

        The delivery (its id and the files its runner writes) is recorded before it starts,
        and that a queue command may run before it runs. Only the runner that claims the
        delivery runs Codex (``codex_turn.py``, review r2 F8). A retry reads what the delivery
        left: a turn Codex started is accepted; one that ended without starting is not (refused
        by the app: through the queue, once); a delivery no runner has claimed yet gets another
        runner for the same delivery, never a new delivery; a queue command that may have run,
        or a runner still undecided, is accepted only once the thread shows the correlation tag
        and is otherwise unknown.
        """
        model, effort, sandbox, approval = settings
        thread_id = str(record["thread_id"])
        name = str(record["session_name"])
        wait = ACCEPT_SECONDS if self.accept_seconds is None else self.accept_seconds
        turn: dict[str, Any] = dict(record.get("turn") or {})

        def save_turn(**fields: Any) -> None:
            record["turn"] = {**dict(record.get("turn") or {}), **fields}
            _write_json(path, record)

        def deliver(files: TurnFiles) -> TurnStart:
            return start_turn(
                thread_id,
                prompt,
                home_root=self.home.root,
                cwd=cwd,
                model=model,
                effort=effort,
                sandbox=sandbox,
                approval=approval,
                env=self.env,
                accept_seconds=self.accept_seconds,
                files=files,
                before_queue=lambda: save_turn(queue=True),
            )

        def queue() -> TurnStart:
            save_turn(queue=True)
            text = prompt_of(files_of(self.home.root, log), prompt)
            queued = queue_turn(thread_id, text, cwd=cwd, env=self.env)
            queued.log = log
            return queued

        log = str(turn.get("log") or "")
        if log:
            if turn.get("queue"):
                if self._find_tagged(cwd, name) == thread_id:
                    return TurnStart(True, "queue", log=log)
                return TurnStart(False, "queue", log=log, reason="queue_unconfirmed")
            files = files_of(self.home.root, log)
            state = turn_state(files)
            if state == "absent":
                # No runner holds it yet (it may be on its way): another runner for the SAME
                # delivery; whichever claims it runs Codex, the other runs nothing.
                return deliver(files)
            if state == "running":
                state = wait_state(files, wait)
            if state == "void":
                return TurnStart(False, "exec", log=log, reason="timeout")
            if state == "started":
                return TurnStart(True, "exec", log=log)
            if state == "writer":
                return queue()
            if state == "ended":
                return TurnStart(False, "exec", log=log, reason="exited", output=turn_output(files))
            if state == "running":
                if self._find_tagged(cwd, name) == thread_id:
                    return TurnStart(True, "exec", log=log)
                return TurnStart(False, "exec", log=log, reason="unsettled")
        files = turn_files(self.home.root, thread_id)
        log = files.log
        # The prompt whole, then the delivery, before anything can run it (r3 F11).
        write_prompt(files, prompt)
        save_turn(delivery=Path(log).stem, log=log, accepted=False)
        return deliver(files)

    @staticmethod
    def _unknown(
        record: Mapping[str, Any], found: Mapping[str, Any], started: TurnStart
    ) -> dict[str, Any]:
        """The first turn may have been delivered: the recovery file stays, nothing is recorded,
        and nothing is sent again (T371 review r1 F1, F4)."""
        thread = str(record["thread_id"])
        return {
            "outcome": "unknown",
            "thread_id": thread,
            "session_name": record["session_name"],
            "purpose": found["purpose"],
            "reason": started.reason,
            "output": started.output,
            "turn": started.receipt(),
            "next": "第一轮是否送达未知，tsw 不会再次投递：稍后用同样的参数再调用 session_launch，"
            "tsw 会按线程第一条消息的关联标记核对；用户在 Codex app 中打开过这个线程时，"
            "请用户确认它是否收到了 worker 说明",
        }

    @staticmethod
    def _new_record(  # noqa: PLR0917 - a recovery record is made of exactly these
        task_id: str, attempt_id: str, generation: int, name: str, thread_id: str, title: str
    ) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "attempt": attempt_id,
            "generation": generation,
            "session_name": name,
            "thread_id": thread_id,
            "title": title,
        }

    def _not_created(
        self, path: Path, record: Mapping[str, Any], generation: int, started: TurnStart
    ) -> dict[str, Any]:
        """The first turn was not accepted: the thread never ran, and the generation is closed
        (DN002 T09); the next start uses a new one."""
        out = run_tool(
            self.ledger,
            self.config,
            self.caller,
            "attempt_reconcile",
            {
                "task_id": record["task_id"],
                "attempt": record["attempt"],
                "generation": generation,
                "outcome": "not_created",
                "command_id": f"session_launch-{_safe(str(record['session_name']))}-not-created",
            },
        )
        path.unlink(missing_ok=True)
        return {
            "outcome": "not_created",
            "thread_id": record["thread_id"],
            "session_name": record["session_name"],
            "reason": started.reason,
            "output": started.output,
            "turn": started.receipt(),
            "events": out.get("events") or [],
            "next": "Codex 没有接受第一轮：这一代次已作废（not_created）。查看 output 中的原因，"
            "需要时再 attempt_start 用新的代次启动",
        }

    @staticmethod
    def _result(
        record: Mapping[str, Any], found: Mapping[str, Any], outcome: str
    ) -> dict[str, Any]:
        thread = str(record["thread_id"])
        return {
            "outcome": outcome,
            "thread_id": thread,
            "session_name": record["session_name"],
            "title": record.get("title"),
            "purpose": found["purpose"],
            "turn": record.get("turn"),
            "open": OPEN_HINT.format(thread=thread),
        }

    # ------------------------------------------------------------------ session_send

    def _recipient_dir(self, conn: Any, who: Identity, to: str) -> Path:
        """Whether ``who`` may send to ``to`` (CX006 §5.4), and the recipient's folder."""
        if who.role == "worker":
            holder = lease.orchestrator_session(conn)
            if to != holder:
                raise rejected(
                    "worker 只能给当前持有调度租约的主会话（whoami 的 orchestrator_session）发消息",
                    reason="recipient_denied",
                    orchestrator_session=holder,
                )
            return self.home.root
        found = row_dict(
            conn.execute(
                "SELECT * FROM attempts WHERE session_ref = ? ORDER BY rowid DESC LIMIT 1", (to,)
            ).fetchone()
        )
        if found is not None and found["phase"] in WORKER_PHASES:
            row = task(conn, str(found["task_id"]))
            return self._session_dir(row, found)
        try:
            spare = row_dict(
                conn.execute(
                    "SELECT * FROM spares WHERE session_ref = ? ORDER BY number DESC LIMIT 1",
                    (to,),
                ).fetchone()
            )
        except Exception:  # a projection from before the spare pool
            spare = None
        if spare is not None and spare["status"] in ("available", "claimed"):
            return self.home.root / str(spare["workdir"])
        raise rejected(
            "主会话只能给本数据目录登记的 worker 与备用会话发消息",
            reason="recipient_denied",
            to=to,
        )

    def send(self, who: Identity, args: Mapping[str, Any]) -> dict[str, Any]:
        to = text(args, "to")
        message = text(args, "message")
        self._require_codex()
        if who.role not in SEND_ROLES or not who.session_id:
            raise rejected("当前角色不能发送会话消息", reason="role_denied", role=who.role)
        if who.role == "orchestrator":
            # A worker's wake needs no lease (it goes to the holder only); the main session's
            # messages are scheduling and need it (F2).
            self._require_lease()
        with self.ledger.view() as conn:
            cwd = self._recipient_dir(conn, who, to)
        message_id = session_messages.new_id()
        delivered = session_messages.compose(message_id, who.session_id, message)
        # Recorded before it can arrive: the recipient's hook checks it (§5.4).
        session_messages.record(self.home, message_id, delivered)
        if who.role == "worker":
            # The main session runs in the user's app with the user's own settings: no overrides.
            model = effort = sandbox = approval = ""
        else:
            model = str(self.config.get("roles.worker.model") or "")
            effort = str(self.config.get("roles.worker.effort") or "")
            sandbox, approval = self._permission("worker")
        started = start_turn(
            to,
            delivered,
            home_root=self.home.root,
            cwd=cwd if cwd.is_dir() else self.home.root,
            model=model or None,
            effort=effort or None,
            sandbox=sandbox,
            approval=approval,
            env=self.env,
            accept_seconds=self.accept_seconds,
        )
        if started.accepted:
            state = "queued" if started.via == "queue" else "accepted"
        elif started.unknown:
            state = "unknown"
        else:
            state = "failed"
        session_messages.record_delivery(
            self.home, message_id, to=to, sender=who.session_id, state=state, turn=started.receipt()
        )
        result: dict[str, Any] = {
            "id": message_id,
            "to": to,
            "delivered": state,
            "turn": started.receipt(),
        }
        if state == "unknown":
            result["note"] = (
                "投递结果未知：tsw 不会重发。先确认对方是否收到（它的回复或账本），再决定是否再发"
            )
        elif state == "failed":
            result["output"] = started.output
        return result

    # ------------------------------------------------------------------ session_apply

    def apply(self, args: Mapping[str, Any]) -> dict[str, Any]:
        task_id = text(args, "task_id")
        attempt_id = text(args, "attempt")
        action = text(args, "action")
        if action not in APPLY_ACTIONS:
            raise rejected("action 必须是 title 或 archive", reason="invalid_input", field="action")
        self._require_codex()
        self._require_lease()
        with self.ledger.view() as conn:
            found = attempt(conn, task_id, attempt_id)
        if found is None:
            raise rejected("attempt 不存在", reason="invalid_attempt")
        if str(found["adapter"] or "") != ADAPTER or not found["session_ref"]:
            raise rejected(
                "只能处理 codex-app-server 的会话；其他宿主的会话由主会话用宿主工具处理",
                reason="unsupported_session",
                adapter=found["adapter"],
            )
        thread = str(found["session_ref"])
        base = {"task_id": task_id, "attempt": attempt_id}
        with self._threads(self.home.root) as threads:
            seen = threads.read(thread)
            if seen is None:
                checked = run_tool(
                    self.ledger,
                    self.config,
                    self.caller,
                    "session_check",
                    {**base, "observed": "thread/read: 线程不存在", "missing": True},
                )
            else:
                observed = {
                    "sessionId": thread,
                    "title": str(seen.get("name") or seen.get("title") or ""),
                    "isArchived": bool(seen.get("archived")),
                }
                checked = run_tool(
                    self.ledger,
                    self.config,
                    self.caller,
                    "session_check",
                    {**base, "observed": observed},
                )
            due = str(checked.get("action") or "none")
            if due == "none" or due != {"title": "rename", "archive": "archive"}[action]:
                return {"done": False, "action": due, "check": checked}
            if due == "rename":
                title = str(checked["title"])
                try:
                    threads.set_name(thread, title)
                    ok, said = True, f"thread/name/set {title}"
                except TswError as exc:
                    ok, said = False, json.dumps(exc.to_dict(), ensure_ascii=False)
                recorded = run_tool(
                    self.ledger,
                    self.config,
                    self.caller,
                    "session_record",
                    {**base, "action": "title", "title": title, "ok": ok, "result": said},
                )
                return {"done": ok, "action": "title", "title": title, "record": recorded}
            try:
                threads.archive(thread)
                ok, said = True, f"thread/archive {thread}"
            except TswError as exc:
                ok, said = False, json.dumps(exc.to_dict(), ensure_ascii=False)
            recorded = run_tool(
                self.ledger,
                self.config,
                self.caller,
                "session_record",
                {**base, "action": "archive", "ok": ok, "result": said},
            )
            return {"done": ok, "action": "archive", "record": recorded}
