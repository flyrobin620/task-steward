"""Archiving the threads reviewers leave in their hosts (DN004 §3.5, T372).

A review thread is continued only within one submission cycle, so once the worker submits, the
attempt's threads are never used again: tsw archives them right after ``submit`` is recorded
(:func:`after_tool`, from the MCP server and ``tsw tool run``). The outcome goes to the submit
result and to ``runs/<task>/<attempt>/review/threads.json``; it is not task state and has no ledger
event. Archiving never fails the submission.

Threads of attempts that ended without a submission, and the ones whose archiving failed, are
listed and archived by ``tsw review threads`` (:func:`scan`, :func:`sweep`): only threads whose
originator is the reviewers' client name, never the user's own.

Reviewers with no archive (``claude-headless``, ``copilot-cli``) are recorded as ``none``; tsw
never deletes a host's records. Standard library only.
"""

# Reviewer records and host thread listings are walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tsw.config import EffectiveConfig
from tsw.errors import ErrorCode, TswError
from tsw.events import utc_now
from tsw.home import Home
from tsw.host.identity import within
from tsw.ledger import Ledger
from tsw.locks import FileLock
from tsw.plugins.catalog import SESSIONS
from tsw.review import codex
from tsw.storage.fs import FsStorage

THREADS_FILE = "threads.json"
# {thread: (status, error)} for the threads given, on the reviewer's own command line.
Archiver = Callable[..., dict[str, tuple[str, str | None]]]
ARCHIVERS: dict[str, Archiver] = {"codex-app-server": codex.archive_threads}
# Lists a host's threads: ``lister(archived=..., executable=...)``.
Lister = Callable[..., list[dict[str, Any]]]
LISTERS: dict[str, Lister] = {"codex-app-server": codex.list_threads}
ORIGINATORS: dict[str, str] = {"codex-app-server": codex.ORIGINATOR}
# A task whose current attempt may still review: its threads may be continued (DN004 §3.5).
UNSUBMITTED = frozenset({"dispatching", "in_progress", "waiting_user", "paused"})
# Threads from elsewhere touched this recently may belong to a round still running.
RECENT_MARGIN = 600
# How long an archiving waits for another one of the same attempt.
ARCHIVE_LOCK_SECONDS = 300.0


@dataclass
class Recorded:
    thread_id: str
    session: str
    executable: str | None
    rounds: list[int] = field(default_factory=lambda: [])


def review_dir(home: Home, task_id: str, attempt: str) -> Path:
    return home.root / "runs" / task_id / attempt / "review"


def recorded(folder: Path) -> list[Recorded]:
    """The threads an attempt's rounds used, from tsw's own ``rK-run.json``, in round order."""
    found: dict[str, Recorded] = {}
    metas: list[tuple[int, dict[str, Any]]] = []
    for path in folder.glob("r*-run.json"):
        stem = path.name[1 : -len("-run.json")]
        if not stem.isdigit():
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict):
            metas.append((int(stem), meta))
    for round_no, meta in sorted(metas, key=lambda m: m[0]):
        thread = meta.get("thread_id")
        if not isinstance(thread, str) or not thread:
            continue
        entry = found.get(thread)
        if entry is None:
            executable = meta.get("executable")
            entry = found[thread] = Recorded(
                thread,
                str(meta.get("session") or ""),
                executable if isinstance(executable, str) and executable else None,
            )
        entry.rounds.append(round_no)
    return list(found.values())


def _read_state(folder: Path) -> dict[str, dict[str, Any]]:
    try:
        state = json.loads((folder / THREADS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    threads = state.get("threads") if isinstance(state, dict) else None
    return {k: v for k, v in (threads or {}).items() if isinstance(v, dict)}


def _write_state(home: Home, folder: Path, threads: Mapping[str, Any]) -> None:
    text = json.dumps({"threads": threads}, ensure_ascii=False, indent=2) + "\n"
    with FsStorage(home).writer():
        tmp = folder / (THREADS_FILE + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(folder / THREADS_FILE)


def _executable(entry: Recorded) -> str | None:
    """The command line that started the thread, if it is still there; else the one on PATH."""
    if entry.executable and Path(entry.executable).is_file():
        return entry.executable
    return None


def archive_attempt(
    home: Home,
    task_id: str,
    attempt: str,
    *,
    up_to_round: int | None = None,
    archivers: Mapping[str, Archiver] | None = None,
) -> dict[str, Any]:
    """Archive the attempt's review threads not archived yet; returns the outcome by status.

    ``up_to_round``: only threads no round after it used, i.e. the submission's own rounds and
    earlier ones; a later cycle's thread may still be continued (DN004 §3.5).
    """
    # One archiving per attempt at a time: the threads file is read, the threads archived and
    # the file written back under this lock, so a replayed submit never overwrites another's
    # outcome (PR #105 review).
    lock = home.locks_dir / f"review-threads-{task_id}-{attempt}.lock"
    with FileLock(lock, timeout=ARCHIVE_LOCK_SECONDS):
        return _archive_attempt(home, task_id, attempt, up_to_round, archivers)


def _archive_attempt(
    home: Home,
    task_id: str,
    attempt: str,
    up_to_round: int | None,
    archivers: Mapping[str, Archiver] | None,
) -> dict[str, Any]:
    folder = review_dir(home, task_id, attempt)
    entries = recorded(folder) if folder.is_dir() else []
    if up_to_round is not None:
        entries = [e for e in entries if max(e.rounds) <= up_to_round]
    use = ARCHIVERS if archivers is None else archivers
    state = _read_state(folder)
    groups: dict[tuple[str, str | None], list[Recorded]] = {}
    now = utc_now()
    changed = False
    for entry in entries:
        previous = state.get(entry.thread_id) or {}
        if (
            previous.get("status") in ("archived", "not_found", "none")
            and previous.get("rounds") == entry.rounds
        ):
            continue
        caps = SESSIONS.get(entry.session)
        if caps is None or not caps.oneshot_archive or entry.session not in use:
            state[entry.thread_id] = {
                "session": entry.session,
                "rounds": entry.rounds,
                "status": "none",
                "at": now,
            }
            changed = True
            continue
        groups.setdefault((entry.session, _executable(entry)), []).append(entry)
    for (session, executable), members in groups.items():
        try:
            results = use[session]([m.thread_id for m in members], executable=executable)
        except Exception as exc:  # never fails the submission: recorded instead
            results = {m.thread_id: ("failed", f"{type(exc).__name__}: {exc}") for m in members}
        for member in members:
            status, error = results.get(member.thread_id, ("failed", "没有结果"))
            state[member.thread_id] = {
                "session": session,
                "rounds": member.rounds,
                "status": status,
                "at": now,
                **({"error": error} if status == "failed" and error else {}),
            }
            changed = True
    if changed:
        _write_state(home, folder, state)
    return summarize(task_id, attempt, state)


def summarize(task_id: str, attempt: str, state: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    failed: list[dict[str, Any]] = []
    for thread, item in state.items():
        status = str(item.get("status"))
        counts[status] = counts.get(status, 0) + 1
        if status == "failed":
            failed.append({"thread_id": thread, "error": item.get("error")})
    out: dict[str, Any] = {
        "task_id": task_id,
        "attempt": attempt,
        "file": f"runs/{task_id}/{attempt}/review/{THREADS_FILE}",
        "counts": counts,
    }
    if failed:
        out["failed"] = failed
        out["next"] = "归档失败的线程会在再次提交时重试，或由 tsw review threads 清理（DN004 §3.5）"
    return out


def after_tool(
    home: Home,
    name: str,
    out: Mapping[str, Any],
    *,
    archivers: Mapping[str, Archiver] | None = None,
) -> dict[str, Any] | None:
    """After a recorded ``submit``: archive the threads of the rounds it submitted (DN004 §3.5).

    Runs after the ledger commit and never raises: the submission stands whatever happens here.
    The attempt and the rounds come from the submission itself, so a repeated submit (the same
    command, answered from the ledger) retries only its own failed threads, never those of a
    later cycle or attempt that may still be continued.
    """
    if name != "submit":
        return None
    for event in out.get("events") or []:
        if event.get("type") != "worker.submitted":
            continue
        task_id = str(event.get("task_id") or "")
        submission = (event.get("data") or {}).get("submission") or {}
        attempt = _attempt_of(task_id, submission)
        if not task_id or attempt is None:
            return None
        try:
            last = _last_round(home, task_id, attempt, submission)
            return archive_attempt(home, task_id, attempt, up_to_round=last, archivers=archivers)
        except Exception as exc:
            return {"task_id": task_id, "attempt": attempt, "error": f"{type(exc).__name__}: {exc}"}
    return None


def _last_round(home: Home, task_id: str, attempt: str, submission: Mapping[str, Any]) -> int:
    """The attempt's last round up to the submission's cycle, whatever its outcome (blocked,
    failed, or before self-review was turned off): later rounds belong to a cycle that may still
    continue its thread. Without the projection, the rounds the submission names."""
    named = [int(r) for r in submission.get("rounds") or [] if isinstance(r, int)]
    cycle = submission.get("cycle")
    if not isinstance(cycle, int):
        return max(named, default=0)
    try:
        with Ledger(home).view() as conn:
            row = conn.execute(
                "SELECT MAX(round) FROM review_rounds WHERE task_id = ? AND attempt = ? "
                "AND cycle <= ?",
                (task_id, attempt, cycle),
            ).fetchone()
    except Exception:
        return max(named, default=0)
    return max([*named, int(row[0])] if row and row[0] is not None else named, default=0)


def _attempt_of(task_id: str, submission: Mapping[str, Any]) -> str | None:
    """The submitting attempt: tsw copies its report to ``runs/<task>/<attempt>/result.md``."""
    path = str((submission.get("report") or {}).get("md_path") or "").split("/")
    if len(path) == 4 and path[0] == "runs" and path[1] == task_id and path[2]:
        return path[2]
    return None


# ---------------------------------------------------------------------------- tsw review threads


@dataclass
class Found:
    thread_id: str
    created: int | None
    updated: int | None
    cwd: str
    task_id: str | None = None
    attempt: str | None = None
    status: str | None = None  # the task's status in this data directory
    skip: str | None = None  # why it is left alone; None: to archive

    def as_dict(self) -> dict[str, Any]:
        return {
            "thread_id": self.thread_id,
            "created": _iso(self.created),
            "updated": _iso(self.updated),
            "cwd": self.cwd,
            "task_id": self.task_id,
            "attempt": self.attempt,
            "task_status": self.status,
            "skip": self.skip,
        }


def _iso(stamp: int | None) -> str | None:
    if stamp is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def _index(home: Home) -> dict[str, tuple[str, str]]:
    """Every thread this data directory's review rounds recorded: thread → (task, attempt)."""
    out: dict[str, tuple[str, str]] = {}
    runs = home.root / "runs"
    if not runs.is_dir():
        return out
    for folder in runs.glob("*/*/review"):
        for entry in recorded(folder):
            out.setdefault(entry.thread_id, (folder.parent.parent.name, folder.parent.name))
    return out


def _from_cwd(home: Home, cwd: str) -> tuple[str, str] | None:
    """``work/<task>/<attempt>/…`` of this data directory."""
    # Codex records Windows folders with the extended-length prefix (CX001).
    plain = cwd[4:] if cwd.startswith("\\\\?\\") else cwd
    if not plain:
        return None
    work = home.root / "work"
    path = Path(plain)
    if not within(path, work):
        return None
    try:
        parts = path.resolve().relative_to(work.resolve()).parts
    except (OSError, ValueError):
        return None
    return (parts[0], parts[1]) if len(parts) >= 2 else None


def _stamp(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def scan(
    home: Home,
    config: EffectiveConfig,
    *,
    session: str = "codex-app-server",
    listers: Mapping[str, Lister] | None = None,
    executable: str | None = None,
    now: float | None = None,
) -> list[Found]:
    """The reviewer's unarchived threads, each with its task and whether to leave it alone."""
    lister = (LISTERS if listers is None else listers)[session]
    originator = ORIGINATORS[session]
    threads = [
        t
        for t in lister(archived=False, executable=executable)
        if t.get("originator") == originator
    ]
    index = _index(home)
    clock = time.time() if now is None else now
    recent = int(config.get("roles.reviewer.timeout_seconds")) + RECENT_MARGIN
    statuses: dict[str, tuple[str, str | None]] = {}
    try:
        with Ledger(home).view() as conn:
            for row in conn.execute("SELECT task_id, status, current_attempt FROM tasks"):
                statuses[str(row[0])] = (str(row[1]), row[2])
    except Exception as exc:
        # Without the tasks' states no local thread can be told safe: list nothing, archive
        # nothing, rather than judge them by their age alone.
        raise TswError(
            ErrorCode.UNAVAILABLE,
            "读不到任务状态，无法判断哪些评审线程还会续用；不列出也不归档",
            reason="ledger_unavailable",
            error=f"{type(exc).__name__}: {exc}",
        ) from exc
    found: list[Found] = []
    for thread in threads:
        item = Found(
            thread_id=str(thread["id"]),
            created=_stamp(thread.get("createdAt")),
            updated=_stamp(thread.get("updatedAt")),
            cwd=str(thread.get("cwd") or ""),
        )
        owner = index.get(item.thread_id) or _from_cwd(home, item.cwd)
        if owner is not None and owner[0] in statuses:
            item.task_id, item.attempt = owner
            item.status, current = statuses[owner[0]]
            if _locked(home, owner[0], owner[1]):
                item.skip = "这个 attempt 正在评审（评审锁被占用）"
            elif item.status in UNSUBMITTED and current == owner[1]:
                item.skip = f"任务尚未提交（{item.status}），后续轮次可能续用"
        elif item.updated is not None and clock - item.updated < recent:
            item.skip = f"最近 {recent // 60} 分钟内更新过，可能是正在进行的一轮"
        found.append(item)
    return sorted(found, key=lambda f: (f.created or 0, f.thread_id))


def _locked(home: Home, task_id: str, attempt: str) -> bool:
    lock = FileLock(home.locks_dir / f"review-{task_id}-{attempt}.lock", timeout=0)
    try:
        lock.acquire()
    except Exception:
        return True
    lock.release()
    return False


def sweep(
    home: Home,
    config: EffectiveConfig,
    *,
    archive: bool,
    confirmed: Iterable[str] | None = None,
    session: str = "codex-app-server",
    listers: Mapping[str, Lister] | None = None,
    archivers: Mapping[str, Archiver] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """``tsw review threads``: list the reviewer's unarchived threads; archive them on request.

    Archiving takes the threads the user confirmed (``confirmed``: ids from an earlier listing)
    and archives those of them that still qualify now: the list can only shrink between the
    listing and the archiving, never take in threads the user has not seen (DN004 §3.5).
    """
    caps = SESSIONS.get(session)
    if caps is None or not caps.oneshot_archive or session not in LISTERS:
        return {
            "session": session,
            "supported": False,
            "reason": "该评审器没有归档概念（DN004 §3.5）",
        }
    if archive and confirmed is None:
        raise TswError(
            ErrorCode.REJECTED,
            "归档需要用户确认过的清单：--from <列出时保存的 JSON> 或 --thread <ID>",
            reason="invalid_input",
        )
    executable = _configured(config, session)
    found = scan(home, config, session=session, listers=listers, executable=executable, now=now)
    todo = [f for f in found if f.skip is None]
    out: dict[str, Any] = {
        "session": session,
        "supported": True,
        "unarchived": len(found),
        "to_archive": len(todo),
        "skipped": len(found) - len(todo),
        "groups": _groups(found),
        "threads": [f.as_dict() for f in found],
    }
    if not archive:
        out["next"] = (
            "把这份 JSON 保存为文件交用户确认；确认后由用户本人在会话外的终端运行 "
            "tsw review threads --archive --from <文件>（或逐个 --thread <ID>；任何会话中运行都会"
            "被拒绝），只归档其中现在仍可归档的线程"
        )
        return out
    wanted = set(confirmed or ())
    dropped = sorted(wanted - {f.thread_id for f in todo})
    todo = [f for f in todo if f.thread_id in wanted]
    out["confirmed"] = len(wanted)
    out["dropped"] = [
        {
            "thread_id": t,
            "reason": next((f.skip for f in found if f.thread_id == t), None)
            or "已不在未归档的线程中",
        }
        for t in dropped
    ]
    use = ARCHIVERS if archivers is None else archivers
    results = use[session]([f.thread_id for f in todo], executable=executable) if todo else {}
    lister = (LISTERS if listers is None else listers)[session]
    try:
        confirmed = {str(t.get("id")) for t in lister(archived=True, executable=executable)}
    except Exception as exc:
        # The archive requests were made: report them, each one unconfirmed (PR #105 review).
        confirmed = set()
        out["confirm_error"] = f"{type(exc).__name__}: {exc}"
    outcome: dict[str, list[str]] = {
        "archived": [],
        "not_found": [],
        "failed": [],
        "unconfirmed": [],
    }
    errors: dict[str, str] = {}
    for item in todo:
        status, error = results.get(item.thread_id, ("failed", "没有结果"))
        if status == "archived" and item.thread_id not in confirmed:
            status = "unconfirmed"
        outcome[status if status in outcome else "failed"].append(item.thread_id)
        if error and status == "failed":
            errors[item.thread_id] = error
    out["result"] = {k: len(v) for k, v in outcome.items()}
    out["failed"] = [{"thread_id": t, "error": errors.get(t)} for t in outcome["failed"]]
    out["unconfirmed"] = outcome["unconfirmed"]
    return out


def confirmed_from_listing(text: str) -> list[str]:
    """The threads to archive in a listing the user confirmed (``tsw review threads --json``
    saved to a file): those it did not skip."""
    try:
        listing = json.loads(text)
    except ValueError as exc:
        raise TswError(
            ErrorCode.REJECTED,
            "--from 不是 tsw review threads --json 的输出",
            reason="invalid_input",
        ) from exc
    rows = listing.get("threads") if isinstance(listing, dict) else None
    return [
        str(t["thread_id"])
        for t in rows or []
        if isinstance(t, dict) and t.get("thread_id") and not t.get("skip")
    ]


def _configured(config: EffectiveConfig, session: str) -> str | None:
    """The reviewer command line in the configuration, when it is this reviewer's."""
    if config.get("roles.reviewer.session") != session:
        return None
    value = config.get("roles.reviewer.executable")
    return str(value) if value else None


def _groups(found: Iterable[Found]) -> list[dict[str, Any]]:
    """Counts by task (this data directory) or ``其他目录``, for the user to confirm."""
    groups: dict[str, dict[str, Any]] = {}
    for item in found:
        key = item.task_id or "其他目录"
        group = groups.setdefault(
            key, {"task_id": item.task_id, "task_status": item.status, "threads": 0, "skip": 0}
        )
        group["threads"] += 1
        group["skip"] += 1 if item.skip else 0
    return sorted(groups.values(), key=lambda g: (g["task_id"] is None, g["task_id"] or ""))
