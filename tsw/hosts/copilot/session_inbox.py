"""Delivering Dashboard messages into running GitHub Copilot app sessions (CP012 §2.4).

GitHub Copilot app 1.6+ ships ``github.exe``
(``%LOCALAPPDATA%\\Programs\\GitHub Copilot\\github.exe`` or ``github`` on ``PATH``) with
``session status --json`` and ``session send``. The Dashboard calls it directly without a shell so
user-confirmed answers (DN025), new-task requests (DN026) and acceptance-dialog follow-up picks
(DN024) reach running Copilot sessions as the user's words.

Standard library only. Tests point ``TSW_COPILOT_GITHUB`` at a Python stand-in (or set it to
``off`` to simulate a machine without the command line).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tsw.host.delivery import MAX_CHARS, SENDER, UNSUPPORTED, Outcome
from tsw.hosts.copilot import install
from tsw.plugins import words
from tsw.winproc import no_window

GITHUB_ENV = "TSW_COPILOT_GITHUB"
TIMEOUT_SECONDS = 30.0
_UNSUPPORTED_MARKERS = ("unrecognized subcommand", "unknown subcommand")
_FAILED_MARKERS = (
    "permission denied",
    "invalid argument",
    "unexpected argument",
    "usage:",
)
_NOT_RUNNING_MARKERS = (
    "not found",
    "no session",
    "archived",
    "not running",
    "not open",
    "cannot connect",
    "failed to connect",
    "connection refused",
    "ipc",
    "pipe",
)


@dataclass(frozen=True)
class Target:
    """A running Copilot session reported by ``github session status``."""

    session_id: str
    name: str = ""


def sessions_dir() -> Path:
    """Copilot sessions are reached through ``github.exe``, not a directory of pipes."""
    return Path()


def command(env: Mapping[str, str] | None = None) -> list[str] | None:
    """The command prefix for ``github.exe``, or None when unavailable or switched off."""
    environ = os.environ if env is None else env
    named = environ.get(GITHUB_ENV)
    if named is not None:
        cleaned = named.strip()
        if not cleaned or cleaned.lower() in ("off", "none"):
            return None
        path = Path(cleaned)
        return (
            [sys.executable, "-X", "utf8", str(path)]
            if path.suffix.lower() == ".py"
            else [str(path)]
        )
    local = environ.get("LOCALAPPDATA")
    if local:
        exe = Path(local) / install.APP_EXE
        if exe.is_file():
            return [str(exe)]
    found = shutil.which("github", path=environ.get("PATH"))
    return [found] if found else None


def _run(
    cmd: list[str], *args: str, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*cmd, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS if timeout is None else timeout,
        creationflags=no_window(),
        check=False,
    )


def _missing_cli() -> Outcome:
    return Outcome(
        UNSUPPORTED,
        f"找不到 {words.w('app')} 命令行（github.exe，需 1.6 或更高版本），"
        "无法把消息投递到运行中的会话：请在会话中直接输入",
    )


def _unsupported_cli() -> Outcome:
    return Outcome(
        UNSUPPORTED,
        f"当前安装的 {words.w('app')} 命令行不支持 session send（需 1.6 或更高版本）："
        "请在会话中直接输入",
    )


def _status(cmd: list[str], host_session_id: str) -> tuple[dict[str, Any] | None, Outcome | None]:
    """Query the session before sending anything; returns ``(info, None)`` when deliverable."""
    try:
        proc = _run(cmd, "session", "status", "--json", "--", host_session_id)
    except subprocess.TimeoutExpired:
        return None, Outcome("not_running", f"查询 {words.w('app')} 会话状态超时")
    except OSError as exc:
        return None, Outcome(
            "not_running", f"无法启动 {words.w('app')} 命令行（{type(exc).__name__}）"
        )
    said = (proc.stderr.strip() or proc.stdout.strip())[:300]
    if proc.returncode != 0:
        if any(marker in said.lower() for marker in _UNSUPPORTED_MARKERS):
            return None, _unsupported_cli()
        return None, Outcome("not_running", f"没有找到正在运行的会话（{said or 'app 未运行'}）")
    try:
        loaded: Any = json.loads(proc.stdout or "{}")
    except ValueError:
        return None, Outcome("not_running", f"{words.w('app')} 返回的会话状态无法解析")
    if not isinstance(loaded, dict) or not loaded:
        return None, Outcome("not_running", "没有找到正在运行的会话")
    info = cast("dict[str, Any]", loaded)
    if info.get("archived") or info.get("archived_at"):
        return None, Outcome("not_running", "会话已归档")
    return info, None


def targets(host_session_id: str, directory: Path | None = None) -> list[Target]:
    """Return a target entry when the Copilot session exists and is not archived."""
    del directory
    if "\x00" in host_session_id:
        return []
    cmd = command()
    if cmd is None:
        return []
    info, problem = _status(cmd, host_session_id)
    if info is None or problem is not None:
        return []
    return [
        Target(
            session_id=str(info.get("id") or host_session_id),
            name=str(info.get("name") or ""),
        )
    ]


def deliver(host_session_id: str, text: str, directory: Path | None = None) -> Outcome:
    """Deliver ``text`` into the Copilot session ``host_session_id`` via ``github session send``."""
    del directory
    if "\x00" in host_session_id or "\x00" in text:
        return Outcome("failed", "消息或会话 ID 包含空字符（NUL），无法投递")
    cmd = command()
    if cmd is None:
        return _missing_cli()
    info, problem = _status(cmd, host_session_id)
    if info is None or problem is not None:
        return problem or Outcome("not_running", "没有找到正在运行的会话")
    target_id = str(info.get("id") or host_session_id)
    if "\x00" in target_id:
        return Outcome("failed", "会话 ID 包含空字符（NUL），无法投递")
    try:
        proc = _run(cmd, "session", "send", "--", target_id, text)
    except subprocess.TimeoutExpired:
        return Outcome("unknown", "投递超时（github session send），不知道消息是否到达会话")
    except OSError as exc:
        return Outcome("failed", f"无法启动 {words.w('app')} 命令行（{type(exc).__name__}）")
    out = proc.stdout.strip()
    if proc.returncode == 0:
        if out in (f"Message sent to {target_id}.", f"Message sent to {host_session_id}."):
            return Outcome("written")
        return Outcome("unknown", f"没有收到投递回执：{out[:200]}")
    said = (proc.stderr.strip() or out)[:300]
    lowered = said.lower()
    if any(marker in lowered for marker in _UNSUPPORTED_MARKERS):
        return _unsupported_cli()
    if any(marker in lowered for marker in _NOT_RUNNING_MARKERS):
        return Outcome("not_running", f"会话不在运行或已归档：{said}")
    if any(marker in lowered for marker in _FAILED_MARKERS):
        return Outcome("failed", f"投递被拒绝：{said}")
    # Any other non-zero exit cannot prove the message was not already submitted (PR #152 review).
    return Outcome(
        "unknown",
        f"投递异常退出（退出码 {proc.returncode}），不知道消息是否到达会话：{said or '无输出'}",
    )


__all__ = [
    "GITHUB_ENV",
    "MAX_CHARS",
    "SENDER",
    "TIMEOUT_SECONDS",
    "Target",
    "command",
    "deliver",
    "sessions_dir",
    "targets",
]
