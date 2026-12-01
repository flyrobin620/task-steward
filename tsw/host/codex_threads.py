"""Codex threads that carry a tsw role, started directly through ``codex app-server``.

T369's prototype (CX001 §4.2) and CX006's worker hosting (§5): tsw itself starts a Codex thread
for a worker in a short-lived ``codex app-server`` (``thread/start``, ``thread/name/set``, the
sidebar section, ``thread/read``, ``thread/list``, ``thread/archive``), and runs each turn in a
``codex exec resume`` process of its own, started detached so that it runs to its end whatever
becomes of the tsw process that started it (:func:`start_turn`, CX006 §5.2). A thread the desktop
app holds refuses ``exec resume`` ("active writer"): the turn then goes through ``codex queue``,
which the app runs as its next turn. The prototype's per-thread MCP registration
(:func:`mcp_server_config`) stays for the live scenario ``codex-worker``; the formal path uses
the tsw plugin's MCP server, which every client of the thread loads (CX006 §3.1).

What it relies on, measured on codex-cli 0.163.0 (CX001 §2):

- ``thread/start`` takes ``cwd``, ``model``, ``sandbox``, ``approvalPolicy`` and a per-thread
  ``config`` overlay, so the tsw MCP server is registered for this thread only, with
  ``TSW_HOST=codex``; the server's tool approval is ``approve`` (tsw checks every call's role
  itself, DN001 §7.1);
- every ``tools/call`` carries the thread in ``_meta.threadId``: that is how the MCP server knows
  the caller (:func:`tsw.host.identity.session_from_meta`);
- ``thread/name/set`` names the thread; once it has run a turn, ``thread/list`` finds it by that
  name (``searchTerm``) and by its directory (DN006 §13 B7);
- the thread outlives this process: it is kept in the user's Codex home, any Codex client
  (the desktop app, ``codex resume``) can continue it, and ``codex queue --thread <name>`` leaves
  it a message that runs when a client next loads it.

Standard library only.
"""

# The app-server protocol is untyped JSON walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any

from tsw.errors import ErrorCode, TswError
from tsw.faults import FaultInjected, fault
from tsw.host.identity import HOST_ENV, within
from tsw.review.codex import AppServer, resolve_executable
from tsw.review.process import NO_WINDOW

CLIENT_NAME = "tsw_codex_threads"  # recorded as the thread's originator
MCP_SERVER = "tsw"
# The script that runs one turn and notes its end (detached from tsw, CX006 §5.2).
TURN_SCRIPT = Path(__file__).resolve().with_name("codex_turn.py")
ACCEPT_SECONDS = 120.0  # how long a turn may take to start before it counts as not accepted
QUEUE_SECONDS = 60.0
ACTIVE_WRITER = "active writer"  # what ``exec resume`` says when the app holds the thread
OUTPUT_CHARS = 2000
# CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, and CREATE_BREAKAWAY_FROM_JOB to outlive a job
# that kills its members when it is closed (Windows only). The runner gets a hidden console of its
# own (not DETACHED_PROCESS: a process without a console makes every console program it starts
# open a visible window; T371).
DETACHED = NO_WINDOW | 0x00000200
BREAKAWAY = 0x01000000


def mcp_server_config(
    home_root: Path,
    *,
    python: str = sys.executable,
    env: Mapping[str, str] | None = None,
    approve: bool = True,
) -> dict[str, Any]:
    """The per-thread ``mcp_servers.tsw`` entry: this checkout's ``tsw mcp`` for ``home_root``.

    ``TSW_HOST=codex`` makes the server take the caller from each call's ``_meta``; ``env`` adds
    variables the server needs (for example ``PYTHONPATH`` to a checkout). With ``approve`` the
    thread runs tsw tools without asking: they are checked by tsw itself.
    """
    entry: dict[str, Any] = {
        "command": python,
        "args": ["-X", "utf8", "-m", "tsw", "--home", str(home_root), "mcp"],
        "env": {**(env or {}), HOST_ENV: "codex"},
    }
    if approve:
        entry["default_tools_approval_mode"] = "approve"
    return entry


@dataclass
class TurnResult:
    thread_id: str
    turn_id: str
    status: str  # completed | failed | interrupted | timeout
    final: str | None
    items: list[dict[str, Any]] = field(default_factory=lambda: [])
    error: str | None = None


def _plain(path: str) -> str:
    r"""Codex records Windows folders with the extended-length prefix (``\\?\C:\...``)."""
    return path[4:] if path.startswith("\\\\?\\") else path


def _summary(item: Mapping[str, Any]) -> dict[str, Any]:
    """What a finished item says, without its text: kind, tool, status (for evidence)."""
    kind = str(item.get("type"))
    out: dict[str, Any] = {"type": kind}
    for key in ("server", "tool", "status"):
        if item.get(key) is not None:
            out[key] = item.get(key)
    if kind == "commandExecution":
        out["status"] = item.get("status")
    return out


# How the app-server says it does not know a thread. The real wording is not measured, so only
# these unambiguous phrases count; any other error is a failed query, never a missing thread.
NOT_FOUND = ("not found", "no thread", "unknown thread", "does not exist")


def not_found(exc: TswError) -> bool:
    error: Any = exc.details.get("error")
    message = str(error.get("message") or "") if isinstance(error, dict) else str(error or "")
    return any(phrase in message.lower() for phrase in NOT_FOUND)


class CodexThreads:
    """One ``codex app-server`` process (stdio) for starting and driving threads.

    Threads are persisted by Codex; closing this object ends only the process, and a turn still
    running at that moment is interrupted.
    """

    def __init__(
        self,
        executable: str | None = None,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.server = AppServer(resolve_executable(executable), cwd=cwd, env=env)
        try:
            self.server.call(
                "initialize",
                {"clientInfo": {"name": CLIENT_NAME, "title": "TaskSteward", "version": "0"}},
            )
            self.server.notify("initialized")
        except BaseException:
            self.server.close()
            raise

    def __enter__(self) -> CodexThreads:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.server.close()

    # ------------------------------------------------------------------ threads

    def start(
        self,
        *,
        name: str,
        cwd: Path,
        model: str | None = None,
        sandbox: str = "workspace-write",
        approval: str = "never",
        writable_roots: Sequence[Path] = (),
        mcp: Mapping[str, Any] | None = None,
    ) -> str:
        """Start a thread in ``cwd`` named ``name``; returns its id (known before any turn).

        Record the id at once: until the thread has run a turn, ``thread/list`` cannot find it,
        by name or by directory (CX001 §9 G5). A failed naming raises ``UNKNOWN`` with the id.
        """
        config: dict[str, Any] = {}
        if mcp is not None:
            config["mcp_servers"] = {MCP_SERVER: dict(mcp)}
        if writable_roots:
            config["sandbox_workspace_write"] = {"writable_roots": [str(p) for p in writable_roots]}
        params: dict[str, Any] = {
            "cwd": str(cwd),
            "sandbox": sandbox,
            "approvalPolicy": approval,
            **({"model": model} if model else {}),
            **({"config": config} if config else {}),
        }
        started = self.server.call("thread/start", params, timeout=120)
        thread_id = str(started["thread"]["id"])
        try:
            self.server.call("thread/name/set", {"threadId": thread_id, "name": name})
        except (TswError, TimeoutError) as exc:
            # The thread exists but has no name, and before its first turn it cannot be listed
            # (CX001 §9 G5): hand the id back so the caller can record or archive it.
            raise TswError(
                ErrorCode.UNKNOWN,
                "Codex 线程已创建但命名失败",
                reason="thread_unnamed",
                thread_id=thread_id,
                name=name,
            ) from exc
        return thread_id

    def send(
        self,
        thread_id: str,
        text: str,
        *,
        effort: str | None = None,
        timeout: float = 600,
    ) -> TurnResult:
        """Start a turn with ``text`` and wait for it to finish (the final agent message)."""
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": text}],
            **({"effort": effort} if effort else {}),
        }
        turn = self.server.call("turn/start", params, timeout=60)
        turn_id = str(turn["turn"]["id"])
        deadline = time.monotonic() + timeout
        items: list[dict[str, Any]] = []
        final: str | None = None
        # notifications that arrived before the turn/start response were parked by ``call``: read
        # them first, or a quick turn's final message and completion are lost (PR #99 review)
        backlog = list(self.server.pending)
        self.server.pending.clear()
        while True:
            try:
                message = backlog.pop(0) if backlog else self.server.next_message(deadline)
            except TimeoutError:
                self.server.call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
                return TurnResult(thread_id, turn_id, "timeout", final, items, "超时")
            method = message.get("method") if message else None
            params_in: dict[str, Any] = (message or {}).get("params") or {}
            if (
                method == "item/completed"
                and params_in.get("threadId") == thread_id
                and params_in.get("turnId") == turn_id  # not a late item of an earlier turn
            ):
                item = params_in.get("item") or {}
                items.append(_summary(item))
                if item.get("type") == "agentMessage":
                    final = item.get("text")
            if method == "turn/completed" and (params_in.get("turn") or {}).get("id") == turn_id:
                done = params_in["turn"]
                error = done.get("error")
                return TurnResult(
                    thread_id,
                    turn_id,
                    str(done.get("status")),
                    final,
                    items,
                    str(error) if error else None,
                )

    def create(self, *, cwd: Path, model: str | None, sandbox: str, approval: str = "never") -> str:
        """``thread/start`` only: a thread in ``cwd`` with no per-thread configuration (the tsw
        plugin gives every client of it the tsw MCP server, CX006 §3.1); returns its id."""
        params: dict[str, Any] = {
            "cwd": str(cwd),
            "sandbox": sandbox,
            "approvalPolicy": approval,
            **({"model": model} if model else {}),
        }
        started = self.server.call("thread/start", params, timeout=120)
        return str(started["thread"]["id"])

    def set_name(self, thread_id: str, name: str) -> None:
        self.server.call("thread/name/set", {"threadId": thread_id, "name": name}, timeout=60)

    def read(self, thread_id: str) -> dict[str, Any] | None:
        """The thread as ``thread/read`` gives it (``name``, ``archived`` when known), or None
        when Codex says it does not know the thread. Any other failure is raised
        (``thread_read_failed``): it says nothing about the thread (T371 review r1 F3)."""
        try:
            found = self.server.call("thread/read", {"threadId": thread_id}, timeout=60)
        except TswError as exc:
            if not_found(exc):
                return None
            raise TswError(
                ErrorCode.UNAVAILABLE,
                "读取 Codex 线程失败",
                reason="thread_read_failed",
                error=exc.details.get("error"),
            ) from exc
        thread = found.get("thread") if isinstance(found, dict) else None
        return dict(thread) if isinstance(thread, dict) else None

    def listed_in(self, cwd: Path) -> list[dict[str, Any]]:
        """The threads Codex lists for the folder ``cwd`` (only threads that ran a turn are
        listed, CX006 §5.3), with their first user message (``preview``)."""
        found = self.server.call("thread/list", {"cwd": str(cwd)}, timeout=60)
        out: list[dict[str, Any]] = []
        for t in (found or {}).get("data", []):
            where = str(t.get("cwd") or "")
            if where and not within(Path(_plain(where)), cwd):
                continue
            out.append({k: t.get(k) for k in ("id", "name", "cwd", "preview")})
        return out

    def section(self, name: str, known: str | None) -> tuple[str, bool]:
        """The sidebar section named ``name``: ``known`` while Codex still has it, else a new
        one. Returns its id and whether it was created (CX006 §7.1)."""
        if known:
            try:
                listed = self.server.call("threadSection/list", {}, timeout=60)
            except TswError:
                listed = None
            sections = listed.get("data") if isinstance(listed, dict) else None
            if not isinstance(sections, list) or any(
                isinstance(x, dict) and x.get("id") == known for x in sections
            ):
                return known, False  # still there, or no way to tell: the move will say
        made = self.server.call("threadSection/create", {"name": name}, timeout=60)
        made = made if isinstance(made, dict) else {}
        section = made.get("section")
        found = section.get("id") if isinstance(section, dict) else None
        found = found or made.get("id") or made.get("sectionId")
        if not found:
            raise TswError(ErrorCode.UNAVAILABLE, "创建线程分组失败", reason="section_failed")
        return str(found), True

    def move(self, thread_id: str, section_id: str) -> None:
        self.server.call(
            "thread/section/move", {"threadId": thread_id, "sectionId": section_id}, timeout=60
        )

    def find(self, name: str, *, under: Path | None = None) -> list[dict[str, Any]]:
        """Threads named exactly ``name``, inside ``under`` when given.

        ``thread/list``'s ``searchTerm`` matches any title containing it, and a generation's name
        (``t001-a1-g1``) is unique only within one data directory: both are narrowed here.
        """
        found = self.server.call("thread/list", {"searchTerm": name}, timeout=60)
        out: list[dict[str, Any]] = []
        for t in (found or {}).get("data", []):
            if t.get("name") != name:
                continue
            if under is not None and not within(Path(_plain(str(t.get("cwd") or ""))), under):
                continue
            out.append({k: t.get(k) for k in ("id", "name", "cwd", "source")})
        return out

    def archive(self, thread_id: str) -> None:
        try:
            self.server.call("thread/archive", {"threadId": thread_id}, timeout=60)
        except TswError as exc:
            raise TswError(
                ErrorCode.UNAVAILABLE, "归档 Codex 线程失败", reason="archive_failed"
            ) from exc


# ---------------------------------------------------------------------- turns (CX006 §5.2)


def config_args(*, model: str | None, effort: str | None, sandbox: str, approval: str) -> list[str]:
    """The ``-c`` overrides of one ``codex exec resume`` turn."""
    out: list[str] = []
    for key, value in (
        ("model", model),
        ("model_reasoning_effort", effort),
        ("sandbox_mode", sandbox),
        ("approval_policy", approval),
    ):
        if value:
            out += ["-c", f'{key}="{value}"']
    return out


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f"-{os.getpid()}-{time.monotonic_ns()}"


def _tail(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-OUTPUT_CHARS:]
    except OSError:
        return ""


def _started(path: Path) -> bool:
    """Whether the turn's ``--json`` output shows ``turn.started`` (measured M3)."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.started":
            return True
    return False


def _spawn(
    command: list[str], *, env: Mapping[str, str] | None, cwd: Path
) -> subprocess.Popen[bytes]:
    """Start ``command`` detached from this process: its own process group, no console and no
    pipe of ours but its standard input, so it outlives us (on Windows, our job too)."""
    environ = dict(env) if env is not None else None
    if sys.platform == "win32":
        try:
            return subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(cwd),
                env=environ,
                creationflags=DETACHED | BREAKAWAY,
            )
        except OSError:  # the job does not allow breaking away: detached is the most we get
            return subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(cwd),
                env=environ,
                creationflags=DETACHED,
            )
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(cwd),
        env=environ,
        start_new_session=True,
    )


def _end_tree(pid: int) -> None:
    """End a turn tsw started and gave up on (it never started), with its children."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
                timeout=30,
                check=False,
            )
        else:
            os.killpg(pid, signal.SIGTERM)


@dataclass
class TurnStart:
    """How the start of one turn went (CX006 §5.2): ``accepted`` once Codex took it;
    ``unknown`` when it may have been taken (a queue command that timed out), which is never
    sent again (T371 review r1 F4)."""

    accepted: bool
    via: str  # exec | queue
    log: str | None = None  # the turn's output, relative to the data directory
    pid: int | None = None
    # not accepted: exited | timeout | queue_failed | unavailable; unknown: queue_timeout,
    # queue_unconfirmed, unsettled
    reason: str | None = None
    output: str = ""

    @property
    def unknown(self) -> bool:
        return not self.accepted and self.reason in (
            "queue_timeout",
            "queue_unconfirmed",
            "unsettled",
        )

    def receipt(self) -> dict[str, Any]:
        out: dict[str, Any] = {"via": self.via, "accepted": self.accepted}
        for key in ("log", "reason"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out


@dataclass(frozen=True)
class TurnFiles:
    """Where one detached turn writes: its ``--json`` output, its errors and its end."""

    out: Path
    err: Path
    done: Path
    log: str  # ``out`` relative to the data directory: what records keep

    @property
    def claim(self) -> Path:
        """Taken by the one runner that runs Codex for this delivery, or ``void`` by tsw."""
        return self.done.with_suffix(".claim")

    @property
    def prompt(self) -> Path:
        """The whole prompt of the delivery: the runner gives it to Codex as its input."""
        return self.done.with_suffix(".prompt")

    @property
    def lost(self) -> Path:
        """Process ids of runners that found the delivery claimed and ran nothing."""
        return self.done.with_suffix(".lost")


def turn_files(home_root: Path, thread_id: str) -> TurnFiles:
    """New files for a turn of ``thread_id`` (``cache/codex-turns/<thread>/<stamp>.*``): named
    before the turn starts, so a caller can record where to look before anything runs."""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in thread_id)
    folder = home_root / "cache" / "codex-turns" / safe
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _stamp()
    out, err, done = (folder / f"{stamp}{suffix}" for suffix in (".jsonl", ".stderr", ".done"))
    return TurnFiles(out, err, done, out.relative_to(home_root).as_posix())


def files_of(home_root: Path, log: str) -> TurnFiles:
    """The files of a turn recorded by its ``log``."""
    out = home_root / log
    return TurnFiles(out, out.with_suffix(".stderr"), out.with_suffix(".done"), log)


def write_prompt(files: TurnFiles, prompt: str) -> None:
    """Write the delivery's prompt whole (temporary file, then rename) before any runner can
    start; a delivery that has one already keeps it, so every runner of it gives Codex the
    same text (T371 review r3 F11)."""
    if files.prompt.is_file():
        return
    files.prompt.parent.mkdir(parents=True, exist_ok=True)
    tmp = files.prompt.with_name(files.prompt.name + f".{os.getpid()}.tmp")
    tmp.write_bytes(prompt.encode("utf-8"))
    tmp.replace(files.prompt)


def prompt_of(files: TurnFiles, default: str) -> str:
    """The delivery's own prompt, or ``default`` when it has none on disk."""
    try:
        return files.prompt.read_bytes().decode("utf-8")
    except OSError:
        return default


def claim_holder(files: TurnFiles) -> str | None:
    """Who holds the delivery's claim: a runner's process id, ``void``, or None (nobody yet)."""
    try:
        return files.claim.read_text(encoding="utf-8").strip() or "?"
    except FileNotFoundError:
        return None
    except OSError:
        return "?"  # there, not readable yet: held


def void_claim(files: TurnFiles) -> bool:
    """Give the delivery up while no runner holds it: a runner starting later runs nothing.
    False when a runner holds it already (T371 review r2 F8)."""
    try:
        fd = os.open(files.claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as held:
        held.write("void\n")
    return True


def turn_state(files: TurnFiles) -> str:
    """What a delivery's files say: ``started`` (Codex accepted the turn), ``writer`` (it
    ended, refused because the app holds the thread), ``ended`` (it ended without starting),
    ``void`` (tsw gave it up before any runner claimed it: Codex never ran), ``running`` (a
    runner holds the claim and nothing is decided yet), ``absent`` (no runner claimed it)."""
    finished = files.done.exists()  # before the output: a turn that started wrote it first
    if _started(files.out):
        return "started"
    if finished:
        said = f"{_tail(files.out)}\n{_tail(files.err)}".lower()
        return "writer" if ACTIVE_WRITER in said else "ended"
    holder = claim_holder(files)
    if holder == "void":
        return "void"
    return "absent" if holder is None else "running"


def turn_output(files: TurnFiles) -> str:
    return f"{_tail(files.out)}\n{_tail(files.err)}".strip()


def wait_state(files: TurnFiles, seconds: float) -> str:
    """:func:`turn_state` once it is decided, or as it is after ``seconds``."""
    deadline = time.monotonic() + seconds
    while True:
        state = turn_state(files)
        if state in ("started", "writer", "ended", "void") or time.monotonic() >= deadline:
            return state
        time.sleep(0.1)


# A batch file that only forwards its arguments to one program (``@"<program>" "<script>" %*``),
# and npm's command shim (``"%dp0%\\node_modules\\…\\codex.js" %*``).
_FORWARD = re.compile(r'^@?"([^"%]+)"\s+"([^"%]+)"\s+%\*\s*$')
_NPM_SHIM = re.compile(r'"%dp0%\\([^"]+\.js)"\s+%\*')


def direct_program(executable: str) -> list[str] | None:
    """How to start ``executable`` without cmd.exe, so arguments with line breaks arrive whole:
    itself, or the program a forwarding batch file runs; None for another batch file."""
    if Path(executable).suffix.lower() not in (".cmd", ".bat"):
        return [executable]
    try:
        lines = Path(executable).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    commands = [line.strip() for line in lines if line.strip()]
    if len(commands) == 1 and (found := _FORWARD.match(commands[0])):
        return [found.group(1), found.group(2)]
    for line in commands:
        shim = _NPM_SHIM.search(line)
        if shim is not None:
            folder = Path(executable).parent
            local = folder / "node.exe"
            node = str(local) if local.is_file() else (shutil.which("node") or "node")
            return [node, str(folder / shim.group(1).replace("\\", os.sep))]
    return None


def queue_turn(
    thread_id: str,
    text: str,
    *,
    cwd: Path,
    executable: str | None = None,
    env: Mapping[str, str] | None = None,
) -> TurnStart:
    """Leave ``text`` in Codex's queue for the thread: the client holding it (the desktop app)
    runs it as its next turn (CX006 §5.2). A command that does not answer in time may have
    queued it: ``queue_timeout``, an unknown outcome (T371 review r1 F4)."""
    try:
        codex = resolve_executable(executable)
    except TswError as exc:
        return TurnStart(False, "queue", reason="queue_failed", output=exc.message)
    program = direct_program(codex)
    if program is None and "\n" in text:
        # cmd.exe ends a batch file's command line at the first line break: the message would
        # arrive cut short. Nothing is sent rather than part of it.
        return TurnStart(
            False,
            "queue",
            reason="queue_failed",
            output=f"{codex} 是批处理文件，无法原样传递多行消息；在 Codex app 中关闭这个线程后重试",
        )
    try:
        proc = subprocess.run(
            [*(program or [codex]), "queue", "--thread", thread_id, "--message", text],
            capture_output=True,
            creationflags=NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(env) if env is not None else None,
            cwd=str(cwd),
            timeout=QUEUE_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return TurnStart(False, "queue", reason="queue_timeout", output=str(exc)[-OUTPUT_CHARS:])
    except OSError as exc:
        return TurnStart(False, "queue", reason="queue_failed", output=str(exc)[-OUTPUT_CHARS:])
    output = f"{proc.stdout}\n{proc.stderr}".strip()[-OUTPUT_CHARS:]
    if proc.returncode != 0:
        return TurnStart(False, "queue", reason="queue_failed", output=output)
    return TurnStart(True, "queue", output=output)


def start_turn(
    thread_id: str,
    prompt: str,
    *,
    home_root: Path,
    cwd: Path,
    model: str | None,
    effort: str | None,
    sandbox: str,
    approval: str,
    executable: str | None = None,
    env: Mapping[str, str] | None = None,
    accept_seconds: float | None = None,
    files: TurnFiles | None = None,
    before_queue: Callable[[], None] | None = None,
) -> TurnStart:
    """Run one turn of ``thread_id`` with ``prompt`` in a detached ``codex exec resume``.

    Accepted once its ``--json`` output shows ``turn.started`` in time. A thread the desktop
    app holds refuses ("active writer"): the prompt then goes through ``codex queue``
    (``before_queue`` runs first, so the caller can record that a queue command may follow). A
    turn that exits without starting is not accepted (``exited``). One that does not start in
    time is not accepted when tsw can still give the delivery up before any runner claimed it
    (``timeout``: Codex never runs for it); once a runner holds the claim its outcome is
    unknown (``unsettled``; tsw's own runner is ended). The output goes to ``files`` (by
    default new ones under ``cache/codex-turns/<thread>/``), its end to the ``.done`` next to
    it; given ``files`` of an earlier delivery, a runner is started again for that same
    delivery, and only the one holding its claim runs Codex (T371 review r2 F8).
    """
    turn = files or turn_files(home_root, thread_id)
    turn.out.parent.mkdir(parents=True, exist_ok=True)
    log = turn.log
    write_prompt(turn, prompt)
    text = prompt_of(turn, prompt)

    def not_started(why: str) -> TurnStart:
        # No runner of ours: an earlier one of this delivery may still claim it. Only a claim
        # tsw voided itself says Codex will never run for it (T371 review r3 F10).
        if turn_state(turn) == "started":
            return TurnStart(True, "exec", log=log)
        if void_claim(turn) or claim_holder(turn) == "void":
            return TurnStart(False, "exec", log=log, reason="unavailable", output=why)
        return TurnStart(False, "exec", log=log, reason="unsettled", output=why)

    try:
        codex = resolve_executable(executable)
    except TswError as exc:
        return not_started(exc.message)
    command = [
        sys.executable,
        "-X",
        "utf8",
        str(TURN_SCRIPT),
        str(turn.done),
        str(turn.out),
        str(turn.err),
        "--",
        codex,
        "exec",
        "resume",
        thread_id,
        "--json",
        *config_args(model=model, effort=effort, sandbox=sandbox, approval=approval),
        # The main session's thread is in the data directory, which is no git repository: without
        # this Codex refuses to run ("Not inside a trusted directory", live codex-dispatch, T371).
        "--skip-git-repo-check",
        "-",
    ]
    try:
        fault("codex_threads.spawn")
        proc = _spawn(command, env=env, cwd=cwd)
    except (OSError, FaultInjected) as exc:
        return not_started(str(exc))
    # Reap it when it ends while this process still runs (it outlives us otherwise): the turn is
    # meant to keep running after this function returns.
    threading.Thread(target=proc.wait, name="codex-turn-reaper", daemon=True).start()
    state = wait_state(turn, ACCEPT_SECONDS if accept_seconds is None else accept_seconds)
    if state == "started":
        return TurnStart(True, "exec", log=log, pid=proc.pid)
    if state == "writer":
        if before_queue is not None:
            before_queue()
        queued = queue_turn(thread_id, text, cwd=cwd, executable=codex, env=env)
        queued.log = log
        return queued
    if state == "ended":
        said = turn_output(turn)
        return TurnStart(False, "exec", log=log, pid=proc.pid, reason="exited", output=said)
    if state == "void" or void_claim(turn):
        # Nobody ran Codex for this delivery, and from now on nobody will.
        return TurnStart(False, "exec", log=log, pid=proc.pid, reason="timeout")
    # Our runner is ended (it holds the claim, or it lost it and has exited already); whether
    # the turn reached Codex before that is not known.
    _end_tree(proc.pid)
    said = turn_output(turn)
    return TurnStart(False, "exec", log=log, pid=proc.pid, reason="unsettled", output=said)
