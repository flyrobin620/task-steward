"""Codex threads that carry a tsw role, started directly through ``codex app-server`` (T369).

A prototype slice of the Codex host (CX001): tsw itself starts a Codex thread for a worker (or any
session that should reach the tsw MCP server), names it after the attempt's generation, gives it
the tsw MCP server for this data directory and sends it turns. It is not wired into dispatch yet:
the live scenario ``codex-worker`` (``tools/live.py``) drives it, and the orchestrator binds the
thread with ``attempt_reconcile`` like any other session.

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

import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any

from tsw.errors import ErrorCode, TswError
from tsw.host.identity import HOST_ENV, within
from tsw.review.codex import AppServer, resolve_executable

CLIENT_NAME = "tsw_codex_threads"  # recorded as the thread's originator
MCP_SERVER = "tsw"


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
