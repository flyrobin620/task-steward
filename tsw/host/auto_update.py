"""The update on closing Claude app, run by the Dashboard service (T398).

DN033 sets the behaviour, CC033 the Windows specifics. The hosted Dashboard service
(the one Task Scheduler starts) runs :class:`Watcher` in a thread while ``update.auto_on_app_close``
is on: it waits for Claude app's main process to exit, waits for the sessions' tsw MCP servers to
end, and when ``origin/main`` is ahead of the product checkout and nothing stands in the way, runs
``tsw host update --auto`` in a child process. A fast-forward whose rebuild, reinstall or render
failed is undone: the checkout goes back to where it was and the old code brings the render, the
plugin copy and the projection back (``--no-pull --auto --rollback-from``). The outcome goes to
``auto_update`` in ``tsw-home.json``; the main session's SessionStart hook tells it once
(:func:`notice`). After an update the service ends itself and Task Scheduler starts it again on
the new code within a minute: the last step, restarting the Dashboard (M-T398-2).

The process table (:mod:`tsw.host.processes`), git and Task Scheduler are real outside tests;
tests point the process table and ``schtasks`` at stand-ins.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from tsw.config import load_config
from tsw.errors import TswError
from tsw.events import utc_now
from tsw.home import Home, announce_auto_update, record_auto_update
from tsw.host import dashboard_service, processes
from tsw.host.processes import Proc
from tsw.host.version import REPO_ROOT, commit_of, git
from tsw.locks import FileLock
from tsw.plugins import registry
from tsw.plugins.api import AppProcess
from tsw.winproc import CREATE_NO_WINDOW

# The host application whose closing starts the update, and how the user calls it, are the host
# plugin's (DN049 §3.9, ``HostIntegration.app_process``); Claude Code's is ``claude.exe``,
# "Claude app".


def app(home: Home | None = None) -> AppProcess:
    """The host application of the data directory's host (the default host without one)."""
    host = registry.host() if home is None else registry.configured_host(load_config(home))
    found = host.app_process()
    if found is None:
        raise RuntimeError("宿主没有可守候的应用进程（update_on_app_close 不可用）")
    return found


def _label(home: Home | None = None) -> str:
    try:
        return app(home).label
    except RuntimeError:  # a host without an app process: use its vocabulary name when known
        if home is not None:
            with contextlib.suppress(Exception):
                return registry.configured_host(load_config(home)).vocabulary().word("app")
        return "宿主应用"


PYTHON_IMAGES = ("python.exe", "pythonw.exe", "python3.exe", "python")
POLL_SECONDS = 15.0
SESSION_WAIT_SECONDS = 60.0
CHILD_TIMEOUT_SECONDS = 1800
POLL_ENV = "TSW_AUTO_UPDATE_POLL_SECONDS"  # tests look more often
SESSION_WAIT_ENV = "TSW_AUTO_UPDATE_SESSION_WAIT_SECONDS"
CHILD_TIMEOUT_ENV = "TSW_AUTO_UPDATE_CHILD_TIMEOUT_SECONDS"
CONFIG_KEY = "update.auto_on_app_close"
# Failures after the fast-forward that leave the new version unusable: undone (DN033).
FATAL = frozenset({"ledger_rebuild", "reinstall", "render"})
# The repository's own gate and live runs (T391's timing rule), wherever they were started.
WORKER_SCRIPTS = ("tools/gate.py", "tools/live.py")


def reopen_step(home: Home | None = None) -> str:
    return f"请再完全退出并重新打开一次 {_label(home)}：有会话在更新完成之前已经启动"


_MCP = re.compile(r"tsw_launch\.py[\"']?\s+mcp(\s|$)")


def _seconds(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        return max(0.01, float(env.get(name) or default))
    except ValueError:
        return default


def _norm(text: str) -> str:
    return text.replace("\\", "/").lower()


def _base(image: str | None) -> str:
    return _norm(image or "").rsplit("/", 1)[-1]


# ---------------------------------------------------------------------- the process table


def is_app_main(proc: Proc, found: AppProcess | None = None) -> bool:
    """The host application's main process (for Claude app: ``claude.exe`` without Electron's
    ``--type=`` (its helpers) and without ``--output-format`` (the Claude Code CLI a session
    runs), CC033)."""
    found = found or app()
    return _base(proc.image) == found.image and found.is_main(proc)


def is_tsw_mcp(proc: Proc) -> bool:
    """A session's tsw MCP server (``tsw_launch.py mcp``)."""
    return proc.command is not None and _MCP.search(proc.command) is not None


def is_worker(proc: Proc, home: Home) -> bool:
    """A process a worker started: its executable or command line under ``<home>/work/``, or the
    repository's gate or live run."""
    work = _norm(str(home.root.resolve() / "work")) + "/"
    image = _norm(proc.image or "")
    command = _norm(proc.command or "")
    if image.startswith(work) or work in command:
        return True
    return any(script in command for script in WORKER_SCRIPTS)


def app_mains(env: Mapping[str, str], home: Home | None = None) -> list[Proc]:
    found = app(home)
    return [p for p in processes.snapshot(env, [found.image]) if is_app_main(p, found)]


def tsw_mcps(env: Mapping[str, str]) -> list[Proc]:
    return [p for p in processes.snapshot(env, PYTHON_IMAGES) if is_tsw_mcp(p)]


def workers(env: Mapping[str, str], home: Home) -> list[Proc]:
    me = os.getpid()
    return [p for p in processes.snapshot(env) if p.pid != me and is_worker(p, home)]


# ---------------------------------------------------------------------- state


def marker_path(env: Mapping[str, str], key: str) -> Path:
    """The run in progress (start, target): a run cut short (the machine shut down right after
    the app was closed) is finished or undone when the service starts again."""
    return dashboard_service.state_dir(env) / f"auto-update-{key}.json"


def update_lock_path(env: Mapping[str, str], key: str) -> Path:
    """One update at a time: the terminal's ``tsw host update`` and the automatic one."""
    return dashboard_service.state_dir(env) / f"update-{key}.lock"


def log_path(env: Mapping[str, str], key: str) -> Path:
    """The watcher's log, appended across service restarts."""
    return dashboard_service.state_dir(env) / "dashboard" / f"{key}.auto-update.log"


def enabled(home: Home) -> bool:
    config = load_config(home)
    return bool(config.valid and config.get(CONFIG_KEY))


def notice(home: Home) -> str | None:
    """What the main session's SessionStart says about the last outcome not yet told (DN033), and
    marks it told; None when there is nothing to tell."""
    try:
        last = announce_auto_update(home)
    except (TswError, OSError, ValueError):
        return None
    if last is None:
        return None
    span = f"{str(last.get('from') or '?')[:12]} → {str(last.get('to') or '?')[:12]}"
    outcome = last.get("outcome")
    reason = f"：{last['reason']}" if last.get("reason") else ""
    notes = f"（{last['notes']}）" if last.get("notes") else ""
    told = "请告诉用户这个结果。"
    if outcome == "updated":
        text = (
            f"上次关闭 {_label(home)} 时，Dashboard 服务已自动更新 tsw（{span}，账本序号 "
            f"{last.get('sequence')}）{notes}{reason}。{told}"
            "按 tsw-update skill 运行 update-plan 验证，并以 update_record 记录（拉取与终端能做的"
            "动作已做）。"
        )
    elif outcome == "rolled_back":
        text = (
            f"上次关闭 {_label(home)} 时自动更新 tsw（{span}）失败{reason}，已退回原来的版本"
            f"{notes}。{told}需要时请用户在会话外的终端运行 tsw host update。"
        )
    elif outcome in ("failed", "rollback_failed"):
        text = (
            f"上次关闭 {_label(home)} 时自动更新 tsw（{span}）失败{reason}{notes}，没有能退回。"
            f"{told}请用户在会话外的终端运行 tsw host update，再按 tsw-update skill 验证。"
        )
    else:
        text = (
            f"上次关闭 {_label(home)} 时有 tsw 的新版本（{span}），自动更新跳过了{reason}{notes}。"
            f"{told}可以在合适的时候再关闭一次 {_label(home)}，或按 tsw-update skill 更新。"
        )
    return text


# ---------------------------------------------------------------------- the watcher


@dataclass
class Watcher:
    """One data directory's watcher, inside its hosted Dashboard service."""

    home: Home
    env: Mapping[str, str]
    stop: threading.Event = field(default_factory=threading.Event)
    repo: Path = REPO_ROOT
    python: str = sys.executable
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    # The Dashboard refuses its writes while this says why (DN033 step 5).
    busy: Callable[[str | None], None] = lambda _why: None

    @property
    def key(self) -> str:
        return dashboard_service.home_key(self.home)

    def run(self) -> bool:
        """Watch until stopped; True when an update ran and the service should end so that Task
        Scheduler starts it again on the new code."""
        poll = _seconds(self.env, POLL_ENV, POLL_SECONDS)
        if registry.configured_host(load_config(self.home)).app_process() is None:
            if not enabled(self.home):
                self.log(f"自动更新未开启（{CONFIG_KEY}），不守候 {_label(self.home)}")
                return False
            self.log(f"{_label(self.home)} 不支持关闭时自动更新（update_on_app_close），不守候")
            return False
        cut_short = marker_path(self.env, self.key).is_file() and not app_mains(self.env, self.home)
        if cut_short and self.resume():
            return True
        told_off = False
        while not self.stop.is_set():
            if not enabled(self.home):
                if not told_off:
                    self.log(f"自动更新未开启（{CONFIG_KEY}），不守候 {_label(self.home)}")
                    told_off = True
                self.stop.wait(poll)
                continue
            told_off = False
            mains = [p.pid for p in app_mains(self.env, self.home)]
            if not mains:
                self.stop.wait(poll)
                continue
            self.log(
                f"守候 {_label(self.home)}（进程 {', '.join(map(str, mains))}），关闭后自动更新 tsw"
            )
            while not self.stop.is_set() and not processes.wait_exit(self.env, mains, poll):
                pass
            if self.stop.is_set():
                return False
            if not enabled(self.home):
                # Turned off while the app ran (DN033): nothing on this close.
                self.log(f"{_label(self.home)} 已退出；自动更新已关闭（{CONFIG_KEY}），不更新")
                continue
            self.log(f"{_label(self.home)} 已退出")
            try:
                if self.after_close():
                    return True
            except Exception as exc:  # one close's failure never ends the watch
                self.log(f"处理这次关闭时出错：{type(exc).__name__}: {exc}；继续守候")
        return False

    # -------------------------------------------------------------- after the app exits

    def after_close(self) -> bool:
        """Steps 2–6 of DN033 once the app has exited; True when an update ran."""
        if marker_path(self.env, self.key).is_file():
            return self.resume()
        wait = _seconds(self.env, SESSION_WAIT_ENV, SESSION_WAIT_SECONDS)
        sessions = [p.pid for p in tsw_mcps(self.env)]
        sessions_left = bool(sessions) and not processes.wait_exit(self.env, sessions, wait)
        ahead = self.ahead()
        if ahead is None:
            return False
        head, target = ahead
        reasons = self.reasons(sessions_left=sessions_left)
        if reasons:
            self.skip(head, target, "；".join(reasons))
            return False
        return self.update(head, target)

    def ahead(self) -> tuple[str, str] | None:
        """``(HEAD, origin/main)`` after a fetch when they differ; None when up to date. A failed
        fetch is recorded as a skip: whether there is anything new is unknown."""
        if git(self.repo, "fetch", "origin") is None:
            head = commit_of(self.repo, "HEAD") or ""
            self.skip(head, None, "git fetch origin 失败（网络或凭据）")
            return None
        head = commit_of(self.repo, "HEAD")
        target = commit_of(self.repo, "origin/main")
        if head is None or target is None or head == target:
            self.log("没有新版本")
            return None
        return head, target

    def reasons(self, *, sessions_left: bool) -> list[str]:
        """What keeps this close from updating (DN033 step 3)."""
        found: list[str] = []
        if sessions_left:
            found.append("会话进程（tsw MCP）在等待时间内没有结束")
        if app_mains(self.env, self.home):
            found.append(f"{_label(self.home)} 已经重新打开")
        left = workers(self.env, self.home)
        if left:
            shown = "；".join(f"{p.pid} {(p.command or p.image or '')[:80]}" for p in left[:3])
            found.append(f"还有 worker 的进程在运行（{shown}）")
        status = git(self.repo, "status", "--porcelain", "--untracked-files=no")
        if status is None or status.strip():
            found.append("产品检出有本地改动")
        branch = (git(self.repo, "branch", "--show-current") or "").strip()
        if branch != "main":
            found.append(f"产品检出不在 main 分支（{branch or '分离的 HEAD'}）")
        current = dashboard_service.task_current(self.env, self.key)
        if current is False:
            found.append(
                "Dashboard 服务的计划任务需要重新登记（没有重复触发，更新后不能自己重启）："
                "在终端运行 tsw dashboard install 或 tsw host update"
            )
        elif current is None:
            found.append("没有找到 Dashboard 服务的计划任务")
        return found

    def skip(self, head: str, target: str | None, reason: str) -> None:
        self.log(f"跳过自动更新：{reason}")
        self._record("skipped", head, target, reason=reason)

    # -------------------------------------------------------------- the update

    def update(self, head: str, target: str) -> bool:
        started = time.time()
        marker = self._mark(head, target, "update")
        self.busy("tsw 正在自动更新，请稍候再试")
        try:
            self.log(f"自动更新 tsw：{head[:12]} → {target[:12]}")
            result, error = self._tsw("host", "update", "--auto", "--json")
            self._settle(head, target, result, error, started=started)
        finally:
            marker.unlink(missing_ok=True)
            self.busy(None)
        return commit_of(self.repo, "HEAD") != head or result is not None

    def resume(self) -> bool:
        """Finish or undo a run cut short; True when it did anything."""
        marker = marker_path(self.env, self.key)
        try:
            data: Any = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            marker.unlink(missing_ok=True)
            return False
        found = cast("dict[str, Any]", data) if isinstance(data, dict) else {}
        head, target = str(found.get("from") or ""), str(found.get("to") or "")
        now = commit_of(self.repo, "HEAD")
        if head and found.get("phase") == "rollback":
            # Cut short while undoing: HEAD may already be back, the restore may not have run
            # (review r1, Copilot): restored again with the old code.
            self.log(f"补做上次被打断的退回（{target[:12]} → {head[:12]}）")
            self.busy("tsw 正在自动更新，请稍候再试")
            try:
                self.rollback(head, target, str(found.get("why") or "上次的退回被打断"), [])
            finally:
                marker.unlink(missing_ok=True)
                self.busy(None)
            return True
        if not head or now == head:
            marker.unlink(missing_ok=True)  # nothing had changed: the next close tries again
            return False
        self.log(f"补做上次被打断的自动更新（{head[:12]} → {now and now[:12]}）")
        self.busy("tsw 正在自动更新，请稍候再试")
        started = time.time()  # before the child: a session opened meanwhile counts
        try:
            result, error = self._tsw("host", "update", "--no-pull", "--auto", "--json")
            self._settle(
                head,
                target or now or "",
                result,
                error,
                started=started,
                note="补做上次被打断的自动更新",
            )
        finally:
            marker.unlink(missing_ok=True)
            self.busy(None)
        return True

    def _settle(
        self,
        head: str,
        target: str,
        result: dict[str, Any] | None,
        error: dict[str, Any] | None,
        *,
        started: float,
        note: str | None = None,
    ) -> None:
        """Undo what cannot stand, then record the outcome."""
        notes = [note] if note else []
        after = commit_of(self.repo, "HEAD")
        if result is None:
            message = str((error or {}).get("message") or "tsw host update 没有给出结果")
            details = cast("dict[str, Any]", (error or {}).get("details") or {})
            if after == head or details.get("reason") == "update_running":
                # Stopped before changing anything (the pull's gate: CI, a dirty checkout), or
                # another update holds the lock and finishes the job: the checkout is its.
                self.skip(head, target, message)
                return
            self.rollback(head, target, message, notes)
            return
        fatal = sorted(FATAL & set(cast("list[str]", result.get("failed") or [])))
        if fatal and after != head:
            self.rollback(head, target, f"{'、'.join(fatal)} 失败", notes, failed_run=result)
            return
        if self._reopened(started):
            notes.append(reopen_step(self.home))
        failed = cast("list[str]", result.get("failed") or [])
        self._record(
            "updated",
            head,
            str(result.get("to") or after or target),
            reason=f"{'、'.join(failed)} 失败（已列入剩余步骤）" if failed else None,
            sequence=result.get("sequence"),
            notes="；".join(notes) or None,
        )
        self.log(f"自动更新完成：{head[:12]} → {str(result.get('to'))[:12]}")

    def rollback(
        self,
        head: str,
        target: str,
        why: str,
        notes: list[str],
        *,
        failed_run: Mapping[str, Any] | None = None,
    ) -> None:
        """Back to ``head``; the old code puts the render, plugin copy and projection back."""
        self.log(f"自动更新失败（{why}），退回 {head[:12]}")
        # Recorded before the checkout moves: a run cut short from here restores again.
        self._mark(head, target, "rollback", why=why)
        # Never under another update (the terminal's): it holds the lock while it runs.
        lock = FileLock(update_lock_path(self.env, self.key), timeout=0)
        try:
            lock.acquire()
        except TswError:
            self._record(
                "rollback_failed",
                head,
                target,
                reason=f"{why}；另一个 tsw 更新正在进行，没有退回",
                notes="；".join(notes) or None,
            )
            return
        try:
            reset = git(self.repo, "reset", "--keep", head)
        finally:
            lock.release()
        if reset is None:
            self._record(
                "rollback_failed",
                head,
                target,
                reason=f"{why}；git reset --keep 失败",
                notes="；".join(notes) or None,
            )
            return
        result, error = self._tsw(
            "host",
            "update",
            "--no-pull",
            "--auto",
            "--no-rules",
            "--json",
            "--rollback-from",
            target,
        )
        ok = result is not None and not (FATAL & set(cast("list[str]", result.get("failed") or [])))
        if not ok:
            message = str((error or {}).get("message") or "恢复没有给出结果")
            self._record(
                "rollback_failed",
                head,
                target,
                reason=f"{why}；恢复旧版本失败：{message}",
                notes="；".join(notes) or None,
            )
            return
        first = (failed_run or {}).get("sequence")
        if first is not None:
            notes.append(f"失败的更新记在账本序号 {first}")
        self._record(
            "rolled_back",
            head,
            target,
            reason=why,
            sequence=(result or {}).get("sequence"),
            notes="；".join(notes) or None,
        )

    def _mark(self, head: str, target: str, phase: str, **extra: str) -> Path:
        """The run in progress, for the next start of the service when this one is cut short."""
        marker = marker_path(self.env, self.key)
        marker.parent.mkdir(parents=True, exist_ok=True)
        data = {"from": head, "to": target, "phase": phase, "at": utc_now(), **extra}
        marker.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return marker

    def _reopened(self, started: float) -> bool:
        """A session started while the update ran: it may have loaded the old plugin copy."""
        return any(p.started is not None and p.started >= started for p in tsw_mcps(self.env))

    def _record(
        self,
        outcome: str,
        head: str,
        target: str | None,
        *,
        reason: str | None = None,
        sequence: Any = None,
        notes: str | None = None,
    ) -> None:
        data: dict[str, Any] = {"at": utc_now(), "outcome": outcome, "from": head, "to": target}
        for name, value in (("reason", reason), ("sequence", sequence), ("notes", notes)):
            if value is not None:
                data[name] = value
        data["announced_at"] = None
        record_auto_update(self.home, data)

    def _tsw(self, *args: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Run ``tsw`` from the product checkout in a child process: its result (stdout's last
        JSON object) and its error (stderr's).

        The output goes to files, not pipes: the child starts the pulled version in a process
        of its own, which would hold a pipe open past a timeout. On a timeout the whole tree
        ends (review r1, Copilot)."""
        command = [
            child_python(self.python),
            "-X",
            "utf8",
            "-m",
            "tsw",
            "--home",
            str(self.home.root),
            *args,
        ]
        folder = dashboard_service.state_dir(self.env) / "dashboard"
        folder.mkdir(parents=True, exist_ok=True)
        out_path = folder / f"{self.key}.auto-update.out"
        err_path = folder / f"{self.key}.auto-update.err"
        limit = _seconds(self.env, CHILD_TIMEOUT_ENV, CHILD_TIMEOUT_SECONDS)
        shown = f"tsw {' '.join(args)}"
        try:
            with (
                out_path.open("w", encoding="utf-8") as out,
                err_path.open("w", encoding="utf-8") as err,
            ):
                proc = subprocess.Popen(
                    command,
                    cwd=str(self.repo),
                    env=dict(self.env),
                    stdout=out,
                    stderr=err,
                    stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                try:
                    code = proc.wait(timeout=limit)
                except subprocess.TimeoutExpired:
                    _end_tree(proc)
                    self.log(f"{shown} 超过 {limit:g} 秒没有结束，已结束它的进程树")
                    return None, {"message": f"{shown} 超过 {limit:g} 秒没有结束"}
        except OSError as exc:
            self.log(f"运行 {shown} 失败：{exc}")
            return None, {"message": str(exc)}
        stdout = out_path.read_text(encoding="utf-8", errors="replace")
        stderr = err_path.read_text(encoding="utf-8", errors="replace")
        for line in (stdout + stderr).splitlines():
            if line.strip() and not line.startswith("{"):
                self.log(f"  {line}")
        # A result goes to stdout, also one with "ok": false (exit code 3: a step failed); an
        # error, when the run stopped, goes to stderr (tsw.cli.main).
        result = _last_json(stdout)
        error = _last_json(stderr)
        if result is None and error is None:
            error = {"message": f"tsw 退出码 {code}"}
        return result, error


def _end_tree(proc: subprocess.Popen[Any]) -> None:
    """End ``proc`` and the processes it started (the pulled version's run)."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=60,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
    if proc.poll() is None:
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=60)


def _last_json(text: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        if line.startswith("{"):
            try:
                value: Any = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return cast("dict[str, Any]", value)
    return None


def child_python(executable: str) -> str:
    """``python.exe`` next to the service's ``pythonw.exe``: the child's output is read."""
    path = Path(executable)
    if path.name.lower() == "pythonw.exe":
        candidate = path.with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return str(path)


def start(
    home: Home,
    env: Mapping[str, str],
    *,
    on_restart: Callable[[], None],
    busy: Callable[[str | None], None],
) -> Watcher | None:
    """Start the watcher thread in the hosted service where there is a process table."""
    if not processes.supported(env):
        return None
    path = log_path(env, dashboard_service.home_key(home))

    def log(line: str) -> None:
        # Appended: the service's own log starts afresh each time it starts, and the watcher's
        # outcome is what the user may want to read after the restart (CC033).
        print(line, flush=True)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(f"{utc_now()} {line}\n")
        except OSError:
            pass

    watcher = Watcher(home, env, busy=busy, log=log)

    def watch() -> None:
        try:
            if watcher.run():
                watcher.log("更新已完成：Dashboard 服务退出，由计划任务用新代码重新启动")
                on_restart()
        except Exception as exc:  # the Dashboard keeps serving
            watcher.log(f"自动更新守候出错：{type(exc).__name__}: {exc}")

    threading.Thread(target=watch, name="tsw-auto-update", daemon=True).start()
    return watcher
