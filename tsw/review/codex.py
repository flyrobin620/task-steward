"""The ``codex-app-server`` reviewer (DN004 §3.1): one read-only thread per review round.

Talks to ``codex app-server`` over stdio JSON-RPC: ``initialize`` → ``thread/start`` (read-only
sandbox, approvals never) → ``turn/start`` (model and effort) → wait for ``turn/completed`` and
take the last non-commentary ``agentMessage`` as the answer. The thread is kept for the next round
of the same cycle; tsw archives an attempt's threads when the worker submits (DN042,
:mod:`tsw.review.threads`). Requests the server sends (approvals, elicitations) are declined.
Standard library only.
"""

# The app-server protocol is untyped JSON walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import json
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tsw.errors import ErrorCode, TswError
from tsw.review.process import NO_WINDOW, ProcessTree

# The client name every review connection gives: Codex records it as the thread's originator, and
# ``tsw review threads`` takes only threads with exactly this one (DN042).
ORIGINATOR = "tsw-review"
# Every source kind a thread may be listed under: review threads are ``vscode`` (CX042), and
# ``thread/list`` without ``sourceKinds`` returns interactive sources only.
SOURCE_KINDS = ("cli", "vscode", "exec", "appServer", "unknown")
# What ``thread/archive`` answers for a thread that has no unarchived record: already archived, or
# never stored (CX042).
NO_ROLLOUT = "no rollout found"


@dataclass
class ReviewRun:
    thread_id: str | None
    status: str
    final_message: str | None
    model: str | None
    error: str | None = None


class AppServer:
    close_wait = 10.0  # seconds the server gets to exit on end of input

    def __init__(
        self,
        executable: str,
        args: tuple[str, ...] = ("app-server",),
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """A JSON-RPC peer over stdio: ``codex app-server`` by default; ``copilot --acp`` speaks
        the same framing (one JSON message per line) and is listed with it (CP041). ``env``
        replaces the inherited environment (T369: Codex threads started for a tsw role)."""
        self.name = f"{Path(executable).stem} {args[0]}" if args else Path(executable).stem
        self.tree = ProcessTree(
            [executable, *args],
            cancelled=cancelled,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.proc: subprocess.Popen[str] = self.tree.proc
        self.next_id = 0
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.pending: list[dict[str, Any]] = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        """Queue every message until end of file; the pipe is closed here, by its only reader."""
        stdout = self.proc.stdout
        assert stdout is not None
        try:
            for line in stdout:
                try:
                    self.messages.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except (OSError, ValueError):  # the pipe broke
            pass
        finally:
            self.messages.put(None)
            with contextlib.suppress(OSError):
                stdout.close()

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def next_message(self, deadline: float) -> dict[str, Any] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        try:
            message = self.messages.get(timeout=remaining)
        except queue.Empty as exc:
            raise TimeoutError from exc
        if message is None:
            raise TswError(
                ErrorCode.UNAVAILABLE,
                f"{self.name} 意外退出",
                reason="reviewer_unavailable",
            )
        if "method" in message and "id" in message:  # a server request: decline it
            self.send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "not handled"},
                }
            )
            return {}
        return message

    def call(self, method: str, params: dict[str, Any], timeout: float = 60) -> Any:
        self.next_id += 1
        mid = self.next_id
        self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            message = self.next_message(deadline)
            if message and message.get("id") == mid:
                if "error" in message:
                    raise TswError(
                        ErrorCode.UNAVAILABLE,
                        f"{method} 失败",
                        reason="reviewer_error",
                        error=message["error"],
                    )
                return message.get("result")
            if message:
                self.pending.append(message)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def close(self) -> None:
        """Let the server exit on end of input, then end whatever is left of its tree.

        The direct child exiting says nothing about its descendants, which may still hold the
        output pipe: the tree is always ended, and the pipe is left to the reader thread (a
        daemon), which sees end of file once no process holds it.
        """
        with contextlib.suppress(OSError):
            if self.proc.stdin:
                self.proc.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=self.close_wait)
        self.tree.end()
        self.reader.join(timeout=5)  # end of file follows once no process holds the pipe


def resolve_executable(configured: str | None) -> str:
    """The reviewer command to start, checked before a round is opened."""
    found = shutil.which(configured or "codex")
    if found is None and configured and Path(configured).is_file():
        found = configured
    if found is None:
        raise TswError(
            ErrorCode.UNAVAILABLE,
            "找不到评审器命令（roles.reviewer.executable 或 PATH 中的 codex）",
            reason="reviewer_unavailable",
            executable=configured or "codex",
        )
    return found


def run_review(
    prompt: str,
    *,
    cwd: Path,
    model: str,
    effort: str,
    timeout_seconds: int,
    executable: str | None = None,
    resume_thread: str | None = None,
    keep_thread: bool = True,
    context_window: int | None = None,
    cancelled: Callable[[], bool] | None = None,
    **_: Any,  # options other reviewers take (add_dirs): the sandbox already reads anywhere
) -> ReviewRun:
    """One review turn on a read-only thread; ``resume_thread`` continues an earlier round."""
    server = AppServer(resolve_executable(executable), cancelled=cancelled)
    thread_id: str | None = None
    try:
        _hello(server)
        settings: dict[str, Any] = {
            "model": model,
            "cwd": str(cwd),
            "approvalPolicy": "never",
            "sandbox": "read-only",
        }
        if context_window:
            settings["config"] = {"model_context_window": context_window}
        if resume_thread:
            with contextlib.suppress(TswError, TimeoutError):
                server.call("thread/unarchive", {"threadId": resume_thread}, timeout=30)
            started = server.call(
                "thread/resume", {"threadId": resume_thread, "excludeTurns": True, **settings}
            )
            if started["thread"]["id"] != resume_thread:
                raise TswError(
                    ErrorCode.UNAVAILABLE, "续用的评审线程不一致", reason="resume_rejected"
                )
        else:
            started = server.call("thread/start", settings)
        thread_id = str(started["thread"]["id"])
        if started.get("model") not in (None, model):
            raise TswError(
                ErrorCode.UNAVAILABLE,
                "评审线程使用的模型与配置不一致",
                reason="model_mismatch",
                requested=model,
                actual=started.get("model"),
            )
        turn = server.call(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [{"type": "text", "text": prompt, "text_elements": []}],
                "model": model,
                "effort": effort,
                "approvalPolicy": "never",
                "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
            },
        )["turn"]
        turn_id = turn["id"]
        final: str | None = None
        status = "timedOut"
        error: str | None = None
        deadline = time.monotonic() + timeout_seconds
        backlog = list(server.pending)
        server.pending.clear()
        try:
            while True:
                message = backlog.pop(0) if backlog else server.next_message(deadline)
                if not message:
                    continue
                params = message.get("params") or {}
                if params.get("threadId") != thread_id:
                    continue
                item = params.get("item") or {}
                done = params.get("turn") or {}
                if (
                    message.get("method") == "item/completed"
                    and item.get("type") == "agentMessage"
                    and item.get("phase") != "commentary"
                    and params.get("turnId") == turn_id
                ):
                    final = item.get("text")
                elif message.get("method") == "turn/completed" and done.get("id") == turn_id:
                    status = str(done.get("status") or "completed")
                    if done.get("error"):
                        error = json.dumps(done["error"], ensure_ascii=False)
                    break
        except TimeoutError:
            with contextlib.suppress(TswError, TimeoutError):
                server.call(
                    "turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=30
                )
        if final is None and status == "completed":
            final = _read_final(server, thread_id, turn_id)
        return ReviewRun(
            thread_id=thread_id, status=status, final_message=final, model=model, error=error
        )
    except TimeoutError as exc:
        raise TswError(
            ErrorCode.UNAVAILABLE, "codex app-server 无响应", reason="reviewer_timeout"
        ) from exc
    finally:
        if thread_id is not None and not keep_thread:
            with contextlib.suppress(TswError, TimeoutError):
                server.call("thread/archive", {"threadId": thread_id}, timeout=30)
        server.close()


def _hello(server: AppServer) -> None:
    server.call(
        "initialize", {"clientInfo": {"name": ORIGINATOR, "version": "1"}, "capabilities": {}}
    )
    server.notify("initialized")


def archive_threads(
    thread_ids: Sequence[str], *, executable: str | None = None
) -> dict[str, tuple[str, str | None]]:
    """Archive review threads on one App Server: ``{thread: (status, error)}``.

    ``archived``; ``not_found`` when Codex has no unarchived record of it (already archived, or
    never stored: Codex answers both alike, CX042); ``failed`` with the reason otherwise. A
    server that cannot be started fails every thread.
    """
    out: dict[str, tuple[str, str | None]] = {}
    if not thread_ids:
        return out
    try:
        server = AppServer(resolve_executable(executable))
    except (TswError, OSError) as exc:
        reason = exc.message if isinstance(exc, TswError) else f"{type(exc).__name__}: {exc}"
        return {t: ("failed", reason) for t in thread_ids}
    try:
        try:
            _hello(server)
        except (TswError, TimeoutError, OSError) as exc:
            return {t: ("failed", _reason(exc)) for t in thread_ids}
        for thread_id in thread_ids:
            try:
                server.call("thread/archive", {"threadId": thread_id}, timeout=30)
                out[thread_id] = ("archived", None)
            except TswError as exc:
                reason = _reason(exc)
                out[thread_id] = ("not_found" if NO_ROLLOUT in reason else "failed", reason)
            except TimeoutError:
                out[thread_id] = ("failed", "thread/archive 超时")
            except OSError as exc:  # the server went away mid-batch: keep what was done
                out[thread_id] = ("failed", f"{type(exc).__name__}: {exc}")
        return out
    finally:
        server.close()


def list_threads(*, archived: bool, executable: str | None = None) -> list[dict[str, Any]]:
    """Every thread Codex lists as archived or not, page by page (CX042)."""
    server = AppServer(resolve_executable(executable))
    try:
        _hello(server)
        found: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {
                "archived": archived,
                "limit": 200,
                "sourceKinds": list(SOURCE_KINDS),
            }
            if cursor:
                params["cursor"] = cursor
            page = server.call("thread/list", params, timeout=120) or {}
            found.extend(t for t in page.get("data") or [] if isinstance(t, dict) and t.get("id"))
            cursor = page.get("nextCursor")
            if not cursor:
                return found
    except TimeoutError as exc:
        raise TswError(
            ErrorCode.UNAVAILABLE, "codex app-server 无响应", reason="reviewer_timeout"
        ) from exc
    finally:
        server.close()


def _reason(exc: BaseException) -> str:
    if isinstance(exc, TswError):
        error = exc.details.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        return f"{exc.message}: {message}" if message else exc.message
    return f"{type(exc).__name__}: {exc}"


def _read_final(server: AppServer, thread_id: str, turn_id: str) -> str | None:
    with contextlib.suppress(TswError, TimeoutError, KeyError, TypeError):
        read = server.call("thread/read", {"threadId": thread_id, "includeTurns": True}, timeout=30)
        for turn in read["thread"]["turns"]:
            if turn.get("id") == turn_id:
                texts = [
                    i.get("text")
                    for i in turn.get("items") or []
                    if i.get("type") == "agentMessage" and i.get("phase") != "commentary"
                ]
                return texts[-1] if texts else None
    return None


def extract_json(text: str | None) -> dict[str, Any] | None:
    """The reviewer must answer with one JSON object; take the outermost braces."""
    if not text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
