"""Detached self-review jobs (DN004 §3.4–3.5). The ledger, not the receipt, decides the outcome."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tsw import lease
from tsw.config import load_config
from tsw.errors import ErrorCode, TswError, rejected
from tsw.faults import fault
from tsw.home import Home, open_home
from tsw.host.identity import SESSION_ENV, resolve
from tsw.locks import FileLock
from tsw.machine.base import Caller, ToolEnv, task_and_attempt
from tsw.machine.guards import require_self_review
from tsw.machine.model import last_round_number, loads, require_substate, review_cycle
from tsw.machine.runner import run_tool
from tsw.review import run
from tsw.review.process import NO_WINDOW
from tsw.storage.fs import atomic_write

PENDING = ("starting", "running")
START_TIMEOUT = 30


def receipt(job: Mapping[str, Any]) -> dict[str, Any]:
    fields = ("protocol", "job_id", "status", "cycle", "round", "head", "self_review")
    public = {k: job[k] for k in fields if k in job}
    if job["status"] in PENDING:
        public["poll_after_seconds"] = 15
    return {**public, **job.get("result", {})}


def _spawn(home: Home, cwd: Path, machine: str, job_id: str, env: Mapping[str, str]) -> None:
    # Import from this product checkout, not from the worker's repository. No inherited stdio:
    # in particular, holding the MCP response pipe open would delay EOF after a disconnect.
    argv = [
        sys.executable,
        "-I",
        "-c",
        "import sys; sys.path.insert(0,sys.argv.pop(1)); "
        "from tsw.review.jobs import execute; execute()",
        str(Path(__file__).resolve().parents[2]),
        str(home.root),
        str(cwd),
        machine,
        job_id,
    ]
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    def launch(extra: int) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            argv,
            env=env,
            start_new_session=os.name != "nt",
            creationflags=flags | extra,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    try:
        child = launch(getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    except PermissionError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
        # Some host jobs forbid breakaway. A normal spawn still outlives a closed stdio server.
        child = launch(0)
    threading.Thread(target=child.wait, daemon=True).start()


class Jobs:
    def __init__(
        self,
        home: Home,
        env: Mapping[str, str],
        cwd: Path,
        machine: str | None = None,
        *,
        timeout: float = 30,
    ) -> None:
        self.home = home
        self.cwd = cwd
        self.machine = machine or lease.this_machine()
        self.config = load_config(home).require_valid()
        self.ledger = run.ledger_for(home, self.config, self.machine, timeout=timeout)
        with self.ledger.view() as conn:
            self.who = resolve(conn, home, env, cwd)
            run.require_worker(self.who)
        self.task_id = str(self.who.task_id)
        self.attempt = str(self.who.attempt)
        self.env = {**env, SESSION_ENV: str(self.who.session_id)}
        self.caller = Caller("worker", self.who.session_id, self.machine)
        self.path = run.job_path(home, self.who)
        self.gate = FileLock(
            home.locks_dir / f"review-job-{self.task_id}-{self.attempt}.lock", timeout=timeout
        )

    def save(self, job: dict[str, Any]) -> None:
        with self.ledger.storage.writer():
            atomic_write(self.path, json.dumps(job, ensure_ascii=False).encode("utf-8"))

    def finish(self, job: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        job.update(status="failed" if result.get("ok") is False else "completed", result=result)
        if "reviewed_head" in result:
            job["head"] = result["reviewed_head"]
        if result.get("outcome") != "review.failed" and not (job["retry"] and "error" in result):
            job.pop("notes", None)
        self.save(job)
        return receipt(job)

    def _state(self) -> dict[str, Any]:
        with self.ledger.view() as conn:
            row, bound = task_and_attempt(conn, ToolEnv(self.config, self.caller), self.task_id)
            if bound["attempt"] != self.attempt:
                raise rejected("当前 attempt 已改变", reason="attempt_not_live")
            cycle = review_cycle(conn, self.task_id, self.attempt, row["cycle"])
            last = last_round_number(conn, self.task_id, self.attempt)
            current = conn.execute(
                "SELECT head, verdict FROM review_rounds WHERE task_id=? AND attempt=? AND round=?",
                (self.task_id, self.attempt, last),
            ).fetchone()
            unavailable = any(
                data["attempt"] == self.attempt and data["round"] == last
                for (raw,) in conn.execute(
                    "SELECT data FROM judgments WHERE task_id=? AND trigger='review.unavailable' "
                    "AND status='open'",
                    (self.task_id,),
                )
                for data in (loads(raw, {}),)
            )
        return {
            **row,
            "last": last,
            "retries": cycle["retries"],
            "unavailable": unavailable,
            "head": current["head"] if current else None,
            "verdict": current["verdict"] if current else None,
        }

    def recover(self, job: dict[str, Any], error: str, *, failure: TswError | None = None) -> None:
        """Called with the execution lock held. A retry shares a round, not a finish command."""
        key = f"review:{job['job_id']}"
        with self.ledger.view() as conn:
            finished = conn.execute(
                "SELECT first_sequence FROM commands WHERE command_id = ?", (key + ":finish",)
            ).fetchone()
            opened = (
                job.get("entered")
                or conn.execute(
                    "SELECT 1 FROM commands WHERE command_id = ?", (key + ":start",)
                ).fetchone()
            )
        row = self._state()
        if row["cycle"] != job["cycle"] or (
            not finished
            and opened
            and (
                row["substate"] != "reviewing"
                or row["last"] != job["number"]
                or row["verdict"]
                or row["unavailable"]
                or row["retries"] != job["retries"]
            )
        ):
            job.update(status="superseded")
            self.save(job)
            return
        if finished:
            event = next(iter(self.ledger.storage.read(since=finished[0] - 1)))
            data = event.data
            if (
                event.command_id != key + ":finish"
                or event.task_id != self.task_id
                or (data.get("attempt"), data.get("cycle"), data.get("round"))
                != (self.attempt, job["cycle"], job["number"])
            ):
                raise TswError(ErrorCode.UNKNOWN, "评审事件与作业不一致")
            if event.type == "review.completed":
                prefix = self.path.parent / f"r{data['round']}"
                result = json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))
                meta = json.loads(
                    prefix.with_name(prefix.name + "-run.json").read_text(encoding="utf-8")
                )
                self.finish(job, run.completed_result(data, result, meta))
                return
            outcome, error = event.type, data["error"]
        elif opened:
            failed = run_tool(
                self.ledger,
                self.config,
                self.caller,
                "review_fail",
                {
                    "task_id": self.task_id,
                    "round": job["number"],
                    "error": error,
                    "command_id": key + ":finish",
                },
            )
            outcome = failed["events"][0]["type"]
        else:
            detail = failure.to_dict() if failure else {"ok": False}
            self.finish(job, {**detail, "error": error})
            return
        self.finish(job, {"ok": False, "outcome": outcome, "error": error, "round": job["number"]})

    def _current(self, owned: bool) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        job = run.read_job(self.home, self.who)
        if (
            owned
            and job
            and (
                job["status"] == "running"
                or (job["status"] == "starting" and time.time() >= job["expires"])
            )
        ):
            self.recover(job, "评审后台进程异常退出或启动超时")
        row = self._state()
        if not job:
            return None, row
        if job["cycle"] != row["cycle"] or row["last"] > job["number"]:
            job.update(status="superseded")
            job.pop("result", None)
        elif row["last"] == job["number"]:
            outcome = job.get("result", {}).get("outcome")
            if job["status"] == "failed" and (
                (not outcome and not job["retry"])
                or row["verdict"]
                or row["retries"] != job["retries"] + int(outcome == "review.failed")
                or row["unavailable"] != (outcome == "review.unavailable")
            ):
                # A synchronous CLI or a low-level tool advanced the round independently.
                return None, row
            job.update(head=row["head"], round=row["last"])
        return job, row

    def status(self, job_id: str | None = None, *, wait: bool = False) -> dict[str, Any]:
        while True:
            with self.gate, run.review_guard(self.home, self.who, observe=True) as owned:
                job, _ = self._current(owned)
            if job_id and (not job or job["job_id"] != job_id):
                raise rejected("评审作业已过期或不存在", reason="stale_job")
            if not job:
                return {"protocol": 2, "status": "idle"}
            if not wait or job["status"] not in PENDING:
                return receipt(job)
            job_id = job["job_id"]
            time.sleep(1)

    def start(
        self,
        *,
        head: str | None = None,
        base: str | None = None,
        notes: str | None = None,
        repos: Mapping[str, Any] | None = None,
        retry_of: str | None = None,
    ) -> dict[str, Any]:
        scope = {"head": head, "base": base, "repos": repos}
        with self.gate, run.review_guard(self.home, self.who, observe=True) as owned:
            previous, row = self._current(owned)
            retry = row["substate"] == "reviewing"
            if previous and previous["status"] != "superseded":
                if retry_of and retry_of == previous["job_id"]:
                    if not retry or previous.get("result", {}).get("outcome") != "review.failed":
                        raise rejected("只能重试本轮已落账的失败", reason="invalid_retry")
                    notes = notes or previous.get("notes")
                elif (
                    previous["status"] in PENDING
                    or row["substate"] == "triaging"
                    or (retry and previous.get("result", {}).get("outcome"))
                ):
                    if retry_of and retry_of != previous["retry_of"]:
                        raise rejected("重试指向旧作业", reason="stale_job")
                    if any(scope.values()) and scope != previous["scope"]:
                        raise rejected("已有其他评审范围，请先续查", reason="review_scope_mismatch")
                    return receipt(previous)
                elif retry:
                    # A launch/preflight failure didn't consume the original failed job.
                    if retry_of and retry_of != previous["retry_of"]:
                        raise rejected("重试指向旧作业", reason="stale_job")
                    retry_of = previous["retry_of"]
                    notes = notes or previous.get("notes")
                elif retry_of:
                    raise rejected("重试指向旧作业", reason="stale_job")
            elif retry_of:
                raise rejected("重试指向旧作业", reason="stale_job")
            require_substate(row, "executing", "revising", "reviewing")
            review = (
                run.started_data(self.ledger, self.task_id, self.attempt, row["last"]).get(
                    "self_review"
                )
                if retry
                else require_self_review(self.config, row)
            )
            if not owned:
                raise run.in_progress()
            if retry and row["unavailable"]:
                raise rejected("本轮评审器不可用，请先上交", reason="review.unavailable")
            job: dict[str, Any] = {
                "protocol": 2,
                "job_id": uuid.uuid4().hex,
                "status": "starting",
                "cycle": row["cycle"],
                "number": row["last"] + int(not retry),
                **({"self_review": review} if review else {}),
                "retries": row["retries"] if retry else 0,
                "retry": retry,
                "retry_of": retry_of,
                "scope": scope,
                "notes": notes,
                "expires": time.time() + START_TIMEOUT,
            }
            self.save(job)
            try:
                _spawn(self.home, self.cwd, self.machine, job["job_id"], self.env)
            except OSError as exc:
                self.recover(job, f"无法启动后台评审：{exc}")
            return receipt(job)


def execute() -> None:
    home, cwd, machine, job_id = sys.argv[1:]
    jobs = Jobs(open_home(Path(home)), os.environ, Path(cwd), machine)
    with run.review_lock(jobs.home, jobs.who, timeout=START_TIMEOUT):
        job = run.read_job(jobs.home, jobs.who)
        if not job or job["job_id"] != job_id or job["status"] != "starting":
            return
        if time.time() >= job["expires"]:
            jobs.recover(job, "评审后台进程启动超时")
            return
        job.update(status="running", pid=os.getpid())
        jobs.save(job)

        def entering_retry() -> None:
            job["entered"] = True
            jobs.save(job)

        try:
            ctx = run.prepare(jobs.home, os.environ, jobs.cwd, machine=machine)
            ctx.job_id = job_id
            scope: Mapping[str, Any] = job["scope"]

            def superseded() -> bool:
                try:
                    with jobs.ledger.view() as conn:
                        row, _ = task_and_attempt(
                            conn, ToolEnv(jobs.config, jobs.caller), jobs.task_id
                        )
                        return row["cycle"] != job["cycle"] or row["substate"] != "reviewing"
                except TswError as exc:
                    return exc.code is not ErrorCode.UNAVAILABLE

            ctx.cancelled = superseded
            result = run.run_locked(
                ctx,
                head=scope.get("head"),
                base=scope.get("base"),
                repos=scope.get("repos"),
                notes=job["notes"],
                expected=(job["cycle"], job["number"], job["retry"]),
                on_retry=entering_retry,
            )
        except TswError as exc:
            jobs.recover(job, exc.message, failure=exc)
            return
        except (OSError, ValueError) as exc:
            jobs.recover(job, f"{type(exc).__name__}: {exc}")
            return
        fault("review.after_finish")
        jobs.finish(job, result)
