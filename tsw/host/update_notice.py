"""The main session's new-version check (DN030 §3.2, CC030 §3; T400).

When the orchestrator holding the lease runs ``attention``, the MCP server asks :func:`due`
whether a check is due (``update.check``: daily, weekly or off; an inconclusive one is retried
after an hour). A due check runs ``tsw host update-check --json`` as a child process in a
background thread (:func:`start`), so ``attention`` never waits for the network; the outcome is
kept in ``cache/update-check.json``. A later ``attention`` gets :func:`take`: the ``update`` item
when an available version brings release notes numbered above the ones already told, marking
them told. Losing the file only tells once more.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from tsw.config import EffectiveConfig
from tsw.events import utc_now
from tsw.home import Home
from tsw.host import release_notes
from tsw.host.version import REPO_ROOT
from tsw.lease import parse_time
from tsw.plugins.words import w
from tsw.storage.fs import atomic_write
from tsw.winproc import no_window

STATE = "update-check.json"
# ``off`` here switches the check off whatever the configuration says: the tests set it, so no
# test's main session fetches the real product repository (docs/development/test-environments.md).
SWITCH_ENV = "TSW_UPDATE_CHECK"
INTERVALS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
RETRY = timedelta(hours=1)
# The outcomes that settle a check until the next interval; the others are retried (RETRY).
CONCLUSIVE = frozenset({"current", "available"})
CHILD_TIMEOUT_SECONDS = 300
READ_TRIES = 5
READ_PAUSE_SECONDS = 0.05
# The outcome fields kept from the child's answer.
KEPT = (
    "outcome",
    "checked_at",
    "base",
    "target",
    "target_date",
    "commits",
    "ci",
    "notes",
    "how",
    "error",
)

_lock = threading.Lock()
_running: set[str] = set()  # data directories with a check in progress in this process


def path(home: Home) -> Path:
    return home.cache_dir / STATE


def load(home: Home) -> dict[str, Any]:
    """The kept state; a missing or damaged file is a check never made. On Windows a reader
    may meet the file while another process replaces it (``PermissionError``): read again."""
    data: Any = None
    for attempt in range(READ_TRIES):
        try:
            data = json.loads(path(home).read_text(encoding="utf-8"))
            break
        except PermissionError:
            if attempt == READ_TRIES - 1:
                return {}
            time.sleep(READ_PAUSE_SECONDS)
        except (OSError, ValueError):
            return {}
    return cast("dict[str, Any]", data) if isinstance(data, dict) else {}


def save(home: Home, state: Mapping[str, Any]) -> None:
    with contextlib.suppress(OSError):  # a lost state only checks or tells once more
        home.cache_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(path(home), json.dumps(state, ensure_ascii=False).encode("utf-8"))


def _older(value: Any, now: str, span: timedelta) -> bool:
    """Whether ``value`` (a time) is ``span`` or more before ``now``; a missing or unreadable
    time counts as long ago."""
    if not isinstance(value, str):
        return True
    try:
        return parse_time(now) - parse_time(value) >= span
    except ValueError:
        return True


def due(state: Mapping[str, Any], config: EffectiveConfig, now: str) -> bool:
    """Whether a check is due: the interval since the last conclusive check has passed, and an
    hour since the last attempt (a check that told nothing, or one still running elsewhere)."""
    span = INTERVALS.get(str(config.get("update.check")))
    if span is None:
        return False
    return _older(state.get("checked_at"), now, span) and _older(
        state.get("attempted_at"), now, RETRY
    )


def command(home: Home, running: Sequence[str]) -> list[str]:
    """The child process: ``python -m tsw host update-check`` from the product checkout, so the
    checkout's current code checks (not the code this server loaded)."""
    words = [sys.executable, "-m", "tsw", "--home", str(home.root), "host", "update-check"]
    for commit in running:
        if commit:
            words += ["--running", commit]
    return [*words, "--json"]


def merge(state: Mapping[str, Any], answer: Any, failure: str | None, now: str) -> dict[str, Any]:
    """The kept state after one check. A conclusive answer (``current``, ``available``) replaces
    the outcome and moves the interval on; any other answer, or none, is only noted as the last
    attempt, so a version found earlier is still told (DN030 §3.2). What was told stays."""
    out = dict(state)
    if isinstance(answer, dict) and cast("dict[str, Any]", answer).get("outcome") in CONCLUSIVE:
        found = cast("dict[str, Any]", answer)
        for key in KEPT:
            out.pop(key, None)
        out.update({k: found[k] for k in KEPT if k in found})
        out.pop("last_attempt", None)
        return out
    attempt: dict[str, Any] = {"at": now}
    if isinstance(answer, dict):
        found = cast("dict[str, Any]", answer)
        attempt.update({k: found[k] for k in ("outcome", "target", "ci", "error") if k in found})
    else:
        attempt.update({"outcome": "error", "error": failure or "没有结果"})
    out["last_attempt"] = attempt
    return out


def run_check(home: Home, running: Sequence[str], env: Mapping[str, str]) -> dict[str, Any]:
    """Run the child and keep its outcome (the background thread's body)."""
    failure: str | None = None
    try:
        proc = subprocess.run(
            command(home, running),
            # Never the server's stdin: that is the host's JSON-RPC channel.
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(REPO_ROOT),
            env=dict(env),
            timeout=CHILD_TIMEOUT_SECONDS,
            creationflags=no_window(),
            check=False,
        )
        answer: Any = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout else None
        if answer is None:
            failure = (proc.stderr or "").strip()[-300:] or f"退出码 {proc.returncode}"
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
        answer, failure = None, str(exc)
    with _lock:
        state = merge(load(home), answer, failure, utc_now())
        save(home, state)
    return state


def start(
    home: Home,
    config: EffectiveConfig,
    running: Sequence[str],
    env: Mapping[str, str],
    now: str | None = None,
) -> bool:
    """Start a background check when one is due and none is running here; True when started.
    The attempt is written first, so another process sees it and waits an hour."""
    if env.get(SWITCH_ENV) == "off":
        return False
    now = now or utc_now()
    key = str(home.root)
    with _lock:
        if key in _running:
            return False
        state = load(home)
        if not due(state, config, now):
            return False
        state["attempted_at"] = now
        save(home, state)
        _running.add(key)

    def body() -> None:
        try:
            run_check(home, running, env)
        finally:
            with _lock:
                _running.discard(key)

    threading.Thread(target=body, name="tsw-update-check", daemon=True).start()
    return True


def item(state: Mapping[str, Any], language: str, installed: int = 0) -> dict[str, Any] | None:
    """The ``update`` item for ``attention``, or None: an available version whose release notes
    go above the ones already told. ``installed`` is the highest note the running version has:
    a version the user installed after the check (closing the app, a terminal update) is not
    told again, and its notes are not listed (review T400 r1 F1)."""
    if state.get("outcome") != "available":
        return None
    found: list[Any] = list(state.get("notes") or [])
    notes = [
        cast("dict[str, Any]", n)
        for n in found
        if isinstance(n, dict) and int(cast("dict[str, Any]", n).get("n") or 0) > installed
    ]
    told = int(state.get("told_n") or 0)
    if release_notes.newest(notes) <= told:
        return None
    key = release_notes.language_key(language)
    listed = sorted(notes, key=lambda n: -int(n["n"]))
    how = str(state.get("how") or "ask_update")
    return {
        "target": state.get("target"),
        "target_date": state.get("target_date"),
        "notes": [
            {
                "n": n["n"],
                "kind": n.get("kind"),
                "date": n.get("date"),
                "text": n.get(key) or n.get("en") or n.get("zh"),
                "new": int(n["n"]) > told,
            }
            for n in listed
        ],
        "how": how,
        "message": message(state, notes, told, key, how),
        "do": "按 tsw-orchestrate skill 的“新版本提示”在这一轮的回复中告诉用户；不自己开始更新",
    }


def message(
    state: Mapping[str, Any],
    notes: Sequence[Mapping[str, Any]],
    told: int,
    language: str,
    how: str,
) -> str:
    """The lines the main session can pass on to the user."""
    rows = sorted(notes, key=lambda n: -int(n["n"]))
    new = "（新）" if language == "zh" else "(new) "
    shown = [
        (new if told and int(n["n"]) > told else "") + release_notes.line(n, language) for n in rows
    ]
    when = state.get("target_date") or str(state.get("target") or "")[:12]
    if language == "zh":
        head = f"tsw 有新版本（{when}）："
        tail = (
            f"完全退出并重新打开 {w('app')} 即可完成更新（关闭后 Dashboard 服务自动更新 tsw；"
            "有任务的进程还在运行时会跳过，下次关闭再更新）。"
            if how == "restart_app"
            else "需要时在主会话说“更新 tsw”（或在会话外的终端运行 tsw host update）。"
        )
    else:
        head = f"A new tsw version is available ({when}):"
        tail = (
            f"Quit and reopen the {w('app')} to finish the update (the Dashboard service updates "
            "tsw when the app closes)."
            if how == "restart_app"
            else "Say “update tsw” in the main session (or run tsw host update in a terminal)."
        )
    return "\n".join([head, *[f"- {s}" for s in shown], tail])


def installed_notes(running: str | None, repo: Path = REPO_ROOT) -> int:
    """The highest release note the running version has (0 when unknown)."""
    return release_notes.newest(release_notes.at(running, repo)) if running else 0


def take(
    home: Home, language: str, running: str | None = None, repo: Path = REPO_ROOT
) -> dict[str, Any] | None:
    """:func:`item` for the version running now (``running``, the MCP server's commit), marking
    its notes told (only the lease holder calls this)."""
    installed = installed_notes(running, repo)
    with _lock:
        state = load(home)
        found = item(state, language, installed)
        if found is None:
            return None
        state["told_n"] = max(int(n["n"]) for n in found["notes"])
        state["told_at"] = utc_now()
        save(home, state)
    return found
