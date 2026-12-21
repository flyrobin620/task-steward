"""``review_run`` over MCP and ``tsw review run`` against a stand-in ``codex app-server``."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_review_run import live_worker
from tests.fixtures import stubborn_server
from tests.machine_harness import ORCH, Harness
from tests.support import REPO_ROOT, child_env, run_tsw, slack
from tsw import lease
from tsw.errors import TswError
from tsw.faults import CRASH_EXIT_CODE
from tsw.home import Home
from tsw.ledger import Ledger
from tsw.machine.base import Caller
from tsw.review import process
from tsw.review.codex import AppServer
from tsw.review.jobs import Jobs
from tsw.review.run import review_lock as process_lock

pytestmark = pytest.mark.use_case("UC-REVIEW-002")

FAKE = REPO_ROOT / "tests" / "fixtures" / "fake_codex_app_server.py"


def fake_codex(tmp_path: Path, answers: list[Any]) -> tuple[Path, dict[str, str]]:
    wrapper = tmp_path / "codex.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    (tmp_path / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
    return wrapper, {
        "FAKE_CODEX_ANSWERS": str(tmp_path / "answers.json"),
        "FAKE_CODEX_LOG": str(tmp_path / "codex.log"),
    }


def bound_worker(
    home: Home, codex: Path, timeout: int = 1800, *, reviewer: dict[str, str] | None = None
) -> Path:
    h = Harness(
        home, {"roles": {"reviewer": {"executable": str(codex), "timeout_seconds": timeout}}}
    )
    h.register("T001", kind="research", reviewer=reviewer or {})
    h.plan("T001")
    workdir = home.root / "work" / "T001" / "a1"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    # The harness schedules as machine "m1"; the CLI below runs on this host.
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    return workdir


@pytest.mark.use_case("UC-REVIEW-006")
def test_a_failed_round_over_mcp_is_retried_from_the_command_line(
    home: Home, tmp_path: Path
) -> None:
    codex, fake_env = fake_codex(tmp_path, ["我觉得可以"])
    workdir = bound_worker(home, codex, reviewer={"model": "gpt-6.3-astra"})
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1", **fake_env)
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "review_run", "arguments": {"head": "draft-1", "notes": "n"}},
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"), "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=workdir,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    started = json.loads(json.loads(proc.stdout)["result"]["content"][0]["text"])
    assert started["status"] == "starting"
    failed = wait_job(started, env, workdir)
    assert (failed["ok"], failed["outcome"], failed["round"]) == (False, "review.failed", 1)

    config_path = home.path("config/task-steward.json")
    settings = json.loads(config_path.read_text("utf-8"))
    settings["roles"]["reviewer"]["effort"] = "high"
    config_path.write_text(json.dumps(settings), encoding="utf-8")
    retried = run_tsw("review", "run", "--json", env=env, cwd=workdir)
    assert retried.returncode == 0, retried.stderr
    out = json.loads(retried.stdout)
    assert (out["round"], out["verdict"], out["reviewed_head"]) == (1, "pass", "draft-1")

    calls = [json.loads(line) for line in (tmp_path / "codex.log").read_text().splitlines()]
    starts = [c["params"] for c in calls if c.get("method") == "thread/start"]
    turns = [c["params"] for c in calls if c.get("method") == "turn/start"]
    assert {(s["model"], s["sandbox"], s["approvalPolicy"]) for s in starts} == {
        ("gpt-6.3-astra", "read-only", "never")
    }
    assert {(t["effort"], t["sandboxPolicy"]["type"]) for t in turns} == {("medium", "readOnly")}
    review = home.root / "runs" / "T001" / "a1" / "review"
    assert json.loads((review / "r1.json").read_text(encoding="utf-8"))["verdict"] == "pass"
    assert (review / "r1-raw.txt").read_text(encoding="utf-8") == "我觉得可以"
    assert "## worker 的说明（已执行的验证等）\n\nn\n" in (review / "r1-request.md").read_text(
        "utf-8"
    )


def alive(pid: int) -> bool:
    listing = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
    )
    return str(pid) in listing.stdout


def wait_for_pid(pid_file: Path, *, timeout: float | None = None, poll: float = 0.05) -> int:
    """Wait until ``pid_file`` is readable and contains a positive integer PID."""
    limit = slack(30) if timeout is None else timeout
    deadline = time.monotonic() + limit
    last_state = "file not created"
    while True:
        try:
            raw = pid_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            last_state = "file not created"
        except PermissionError as exc:
            last_state = f"unreadable ({exc})"
        else:
            if not raw:
                last_state = "empty file"
            else:
                try:
                    pid = int(raw)
                except ValueError:
                    last_state = f"non-integer content {raw!r}"
                else:
                    if pid > 0:
                        return pid
                    last_state = f"non-positive pid {pid}"
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"timed out after {limit:.2f}s waiting for a valid PID in {pid_file}: {last_state}"
            )
        time.sleep(poll)


def test_wait_for_pid_waits_past_empty_file_and_transient_read_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-T458-1: a newly created 0-byte pid file or a Windows sharing error is retried."""
    pid_file = tmp_path / "child.pid"
    real_read_text = Path.read_text
    calls = 0

    def staged_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal calls
        if self == pid_file:
            calls += 1
            if calls == 1:
                return real_read_text(self, *args, **kwargs)  # FileNotFoundError
            if calls == 2:
                self.write_text("", encoding="utf-8")
                return real_read_text(self, *args, **kwargs)  # empty file
            if calls == 3:
                raise PermissionError("sharing violation")
            if calls == 4:
                self.write_text("4242\n", encoding="utf-8")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", staged_read_text)
    assert wait_for_pid(pid_file, timeout=slack(5), poll=0.01) == 4242
    assert calls == 4

    empty = tmp_path / "empty.pid"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(AssertionError, match="empty file"):
        wait_for_pid(empty, timeout=0.02, poll=0.005)


def test_stubborn_server_writes_pid_atomically_and_cleans_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``stubborn_server.write_pid`` never exposes a 0-byte target and removes temp leftovers."""
    out = tmp_path / "pids"
    pid_file = out / "child.pid"
    stubborn_server.write_pid(pid_file)
    assert int(pid_file.read_text(encoding="utf-8")) == os.getpid()
    assert list(out.iterdir()) == [pid_file]

    failed = out / "failed.pid"

    def boom(self: Path, target: Path) -> Path:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="simulated replace failure"):
        stubborn_server.write_pid(failed)
    assert not failed.exists()
    assert list(out.iterdir()) == [pid_file]


def test_closing_the_server_ends_the_wrapper_and_its_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    stubborn = REPO_ROOT / "tests" / "fixtures" / "stubborn_server.py"
    wrapper = tmp_path / "server.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{stubborn}" "{pid_file}"\r\n', encoding="utf-8")
    monkeypatch.setattr(AppServer, "close_wait", 0.5)
    server = AppServer(str(wrapper))
    try:
        child = wait_for_pid(pid_file)
        assert alive(child)
    finally:
        server.close()
    assert server.proc.poll() is not None
    assert not alive(child)


def test_a_child_left_holding_the_pipe_is_ended_without_waiting_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    fixtures = REPO_ROOT / "tests" / "fixtures"
    wrapper = tmp_path / "server.cmd"
    wrapper.write_text(
        f'@"{sys.executable}" "{fixtures / "orphaning_server.py"}" '
        f'"{fixtures / "stubborn_server.py"}" "{pid_file}"\r\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(AppServer, "close_wait", 5.0)
    server = AppServer(str(wrapper))
    try:
        child = wait_for_pid(pid_file)
        started = time.monotonic()
        server.close()  # the wrapper exits at end of input; its grandchild does not
    except BaseException:
        server.close()
        raise
    assert time.monotonic() - started < 20
    assert server.proc.poll() is not None
    assert not alive(child)


def test_without_a_job_the_reviewer_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        # EOF on the bootstrap's gate must close stdout without ever exec'ing the reviewer.
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from tsw.review.process import ProcessTree; "
                "ProcessTree([sys.executable, '-c', 'print(123)'])",
            ],
            env=child_env(TSW_TEST_FAULTS="review.before_watchdog:exit"),
            capture_output=True,
            timeout=slack(10),
            check=False,
        )
        assert proc.returncode == CRASH_EXIT_CODE and not proc.stdout
        return
    pid_file = tmp_path / "child.pid"
    stubborn = REPO_ROOT / "tests" / "fixtures" / "stubborn_server.py"
    monkeypatch.setattr(process._kernel32, "AssignProcessToJobObject", lambda *_: 0)  # pyright: ignore[reportUnknownLambdaType]
    with pytest.raises(TswError) as refused:
        process.ProcessTree([sys.executable, str(stubborn), str(pid_file)])
    assert refused.value.details["reason"] == "reviewer_unavailable"
    time.sleep(2)
    assert not pid_file.exists()  # ended while still suspended


def wait_job(started: dict[str, Any], env: dict[str, str], cwd: Path) -> dict[str, Any]:
    proc = run_tsw(
        "review", "status", "--job-id", started["job_id"], "--wait", "--json", env=env, cwd=cwd
    )
    assert proc.returncode in (0, 3), proc.stderr
    result = json.loads(proc.stdout)
    assert result["job_id"] == started["job_id"]
    assert result["status"] in ("completed", "failed")
    return result


def mcp_call(
    arguments: dict[str, Any], env: dict[str, str], cwd: Path, name: str = "review_run"
) -> dict[str, Any]:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"), "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(json.loads(proc.stdout)["result"]["content"][0]["text"])


def test_disconnect_then_poll_and_replay_the_same_job(home: Home, tmp_path: Path) -> None:
    codex, fake = fake_codex(tmp_path, [])
    cwd = bound_worker(home, codex)
    marker = tmp_path / "waiting.pid"
    env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="w-1",
        FAKE_CODEX_BARRIER=str(marker),
        FAKE_CODEX_LIMIT=str(slack(90)),
        **fake,
    )
    args = {"head": "draft-1", "notes": "review compatibility and rollback"}
    try:
        before = time.monotonic()
        started = mcp_call(args, env, cwd)  # each call exits its stdio server
        assert time.monotonic() - before < 10
        assert started["status"] == "starting" and "verdict" not in started
        wait_for_pid(marker)
        before = time.monotonic()
        pending = mcp_call({}, env, cwd, "review_status")
        assert time.monotonic() - before < 10
        assert pending["status"] == "running" and pending["job_id"] == started["job_id"]
        assert pending["round"] == 1 and pending["head"] == "draft-1"
        assert mcp_call(args, env, cwd)["job_id"] == started["job_id"]
        assert "review_scope_mismatch" in mcp_error({"head": "draft-2"}, env, cwd)
        refused = run_tsw("review", "run", "--json", env=env, cwd=cwd)
        assert "review_in_progress" in refused.stderr
    finally:
        marker.with_suffix(".release").touch()
    done = wait_job(started, env, cwd)
    assert done["verdict"] == "pass"
    assert mcp_call(args, env, cwd)["job_id"] == done["job_id"]
    assert mcp_call({"job_id": done["job_id"]}, env, cwd, "review_status")["verdict"] == "pass"
    assert [e.type for e in Ledger(home).storage.read() if e.type.startswith("review.")] == [
        "review.started",
        "review.completed",
    ]


@pytest.mark.use_case("UC-REVIEW-007")
def test_new_cycle_reaps_the_running_reviewer_and_releases_the_lock(
    home: Home, tmp_path: Path
) -> None:
    codex, fake = fake_codex(tmp_path, [])
    h = Harness(home, {"roles": {"reviewer": {"executable": str(codex)}}})
    cwd = live_worker(h, tmp_path)
    marker = tmp_path / "old.pid"
    env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="w-1",
        FAKE_CODEX_BARRIER=str(marker),
        FAKE_CODEX_LIMIT=str(slack(90)),
        **fake,
    )
    jobs = Jobs(home, env, cwd, "m1")
    first = jobs.start(head="draft")
    try:
        child = wait_for_pid(marker)
        h.run(
            "task_update",
            task_id="T001",
            goal="新目标",
            acceptance=["新验收"],
            self_review="required",
            user_source=h.source("T001", 1, "self_review:required"),
        )
        assert jobs.status(first["job_id"])["status"] == "superseded"
        with process_lock(home, jobs.who, timeout=slack(30)):
            assert not alive(child)
    finally:
        marker.with_suffix(".release").touch()
    second = jobs.start(head="draft")
    assert second["cycle"] == 2
    assert second["self_review"] == {"mode": "required", "source": "task"}
    done = jobs.status(second["job_id"], wait=True)
    assert done["verdict"] == "pass" and done["self_review"] == second["self_review"]
    assert [e.data["cycle"] for e in h.ledger.storage.read() if e.type == "review.completed"] == [2]


def test_preflight_keeps_the_structured_failure_without_opening_a_round(
    home: Home, tmp_path: Path
) -> None:
    codex, fake = fake_codex(tmp_path, [])
    cwd = bound_worker(home, codex)
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1", **fake)
    failed = wait_job(mcp_call({}, env, cwd), env, cwd)
    assert failed["code"] == "REJECTED" and failed["details"]["reason"] == "head_missing"
    assert failed["error"] and "round" not in failed
    assert not any(e.type == "review.started" for e in Ledger(home).storage.read())


def test_retry_that_cannot_spawn_never_consumes_another_attempt(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex, fake = fake_codex(tmp_path, ["invalid", "echo-pass"])
    cwd = bound_worker(home, codex)
    # Only the explicit caller environment knows the fake reviewer's paths.
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1", **fake)
    jobs = Jobs(home, env, cwd)
    first = jobs.start(head="draft", notes="check rollback")
    failed = wait_job(first, env, cwd)
    assert failed["outcome"] == "review.failed"

    def refused(*args: object) -> None:
        raise OSError("cannot spawn")

    with monkeypatch.context() as patch:
        patch.setattr("tsw.review.jobs._spawn", refused)
        bad = jobs.start(retry_of=first["job_id"])
    assert bad["status"] == "failed" and "outcome" not in bad
    assert "cannot spawn" in jobs.status(bad["job_id"])["error"]
    original = {"retry_of": first["job_id"]}
    wrong = wait_job(mcp_call({**original, "head": "other"}, env, cwd), env, cwd)
    assert wrong["details"]["reason"] == "retry_scope_mismatch" and "outcome" not in wrong
    assert "stale_job" in mcp_error({"retry_of": "unrelated"}, env, cwd)
    fixed = mcp_call({**original, "head": "draft"}, env, cwd)
    done = wait_job(fixed, env, cwd)
    assert done["verdict"] == "pass" and done["round"] == 1
    assert done["self_review"] == first["self_review"] == fixed["self_review"]
    assert "check rollback" in home.path("runs/T001/a1/review/r1-request.md").read_text("utf-8")
    assert [e.type for e in Ledger(home).storage.read() if e.type.startswith("review.")] == [
        "review.started",
        "review.failed",
        "review.completed",
    ]


@pytest.mark.parametrize("crash", [True, False])
def test_backend_death_or_timeout_fails_once_and_retry_reuses_round(
    home: Home, tmp_path: Path, crash: bool
) -> None:
    codex, fake = fake_codex(tmp_path, [])
    cwd = bound_worker(home, codex, timeout=60 if crash else 2)
    marker = tmp_path / "waiting.pid"
    env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="w-1",
        FAKE_CODEX_BARRIER=str(marker),
        FAKE_CODEX_LIMIT=str(slack(90)),
        **fake,
    )
    started = mcp_call({"head": "draft"}, env, cwd)
    try:
        child = wait_for_pid(marker)
        if crash:
            job = json.loads(
                home.path("runs", "T001", "a1", "review", "job.json").read_text("utf-8")
            )
            assert job["job_id"] == started["job_id"] and job["status"] == "running"
            os.kill(job["pid"], signal.SIGTERM)
        failed = wait_job(started, env, cwd)
        assert failed["outcome"] == "review.failed"
        assert ("异常退出" if crash else "timedOut") in failed["error"]
        assert not alive(child)
    finally:
        marker.with_suffix(".release").touch()
    assert mcp_call({"head": "draft"}, env, cwd)["status"] == "failed"
    retry = {"retry_of": started["job_id"]}
    second = mcp_call(retry, env, cwd)
    assert second["job_id"] != started["job_id"]
    assert mcp_call(retry, env, cwd)["job_id"] == second["job_id"]
    done = wait_job(second, env, cwd)
    assert (done["round"], done["reviewed_head"]) == (1, "draft")
    assert [e.type for e in Ledger(home).storage.read() if e.type.startswith("review.")] == [
        "review.started",
        "review.failed",
        "review.completed",
    ]


@pytest.mark.parametrize("answer", ["echo-pass", "invalid"])
def test_crash_after_ledger_commit_recovers_the_exact_outcome(
    home: Home, tmp_path: Path, answer: str
) -> None:
    codex, fake = fake_codex(tmp_path, [answer])
    cwd = bound_worker(home, codex)
    env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="w-1", TSW_TEST_FAULTS="review.after_finish:exit", **fake
    )
    started = mcp_call({"head": "draft"}, env, cwd)
    done = wait_job(started, env, cwd)
    if answer == "echo-pass":
        assert done["verdict"] == "pass" and done["reviewed_head"] == "draft"
    else:
        assert done["outcome"] == "review.failed" and "JSON" in done["error"]
    assert mcp_call({}, env, cwd, "review_status")["status"] == done["status"]
    assert len([e for e in Ledger(home).storage.read() if e.type.startswith("review.")]) == 2


def test_claude_reviews_over_mcp_without_the_hosts_variables(home: Home, tmp_path: Path) -> None:
    # claude-headless (CC004): tsw starts claude -p itself and reads the answer back; the MCP
    # server runs inside a Claude Code session, whose variables never reach the reviewer.
    wrapper = tmp_path / "claude.cmd"
    fake = REPO_ROOT / "tests" / "fixtures" / "fake_claude.py"
    wrapper.write_text(f'@"{sys.executable}" "{fake}" %*\r\n', encoding="utf-8")
    (tmp_path / "answers.json").write_text(json.dumps(["echo-pass"]), encoding="utf-8")
    reviewer = {"session": "claude-headless", "model": "sonnet", "executable": str(wrapper)}
    h = Harness(home, {"roles": {"reviewer": reviewer}})
    h.register("T001", kind="research")
    h.plan("T001")
    workdir = home.root / "work" / "T001" / "a1"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    env = child_env(
        CLAUDE_CODE_HOST_SESSION_ID="w-1",
        ANTHROPIC_BASE_URL="http://127.0.0.1:9",
        FAKE_REVIEWER_ANSWERS=str(tmp_path / "answers.json"),
        FAKE_REVIEWER_LOG=str(tmp_path / "claude.log"),
    )
    # The hand-back of T325's subagent reviewer is gone: said so, no round is opened.
    refused = mcp_error({"round": 1, "result": "{}"}, env, workdir)
    assert "不再接受交回的评审结果" in refused
    done = wait_job(mcp_call({"head": "draft-1"}, env, workdir), env, workdir)
    assert (done["round"], done["verdict"], done["reviewed_head"]) == (1, "pass", "draft-1")
    call = json.loads((tmp_path / "claude.log").read_text(encoding="utf-8").splitlines()[0])
    assert call["inherited"] == []
    assert done["thread_id"] == call["argv"][call["argv"].index("--session-id") + 1]
    gone = run_tsw("review", "run", "--round", "1", "--json", env=env, cwd=workdir)
    assert gone.returncode != 0 and "--round" in gone.stderr


def mcp_error(arguments: dict[str, Any], env: dict[str, str], cwd: Path) -> str:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "review_run", "arguments": arguments},
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"), "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.mark.use_case("UC-MULTIREPO-002")
def test_extra_repositories_are_reviewed_over_mcp_and_the_command_line(
    home: Home, tmp_path: Path
) -> None:
    """DN039 §2: ``repos`` over MCP and ``--repo-head`` / ``--repo-base`` on the command line
    name an extra repository's range; the round reviews it and records its HEAD."""
    from tests.component.test_workspace import checkout, git  # noqa: PLC0415

    other = tmp_path / "other"
    other.mkdir()
    demo, deck = checkout(tmp_path), checkout(other)
    codex, fake_env = fake_codex(tmp_path, [])
    merge = {"push": True, "create_pr": True, "merge": True}
    h = Harness(
        home,
        {
            "repositories": {
                "demo": {"path": str(demo), "repository": "example/demo", "delivery": merge},
                "deck": {"path": str(deck), "repository": "example/deck", "delivery": merge},
            },
            "roles": {"reviewer": {"executable": str(codex)}},
        },
    )
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    h.ledger.commit(lease.release("orch-1", machine="m1", actor=ORCH.actor()))
    root = home.root / "work" / "T001" / "a1"
    heads: dict[str, str] = {}
    for repo in ("demo", "deck"):
        (root / repo / f"{repo}.txt").write_text(repo, encoding="utf-8")
        git(root / repo, "add", f"{repo}.txt")
        git(root / repo, "commit", "-q", "-m", repo)
        heads[repo] = git(root / repo, "rev-parse", "HEAD")
    deck_base = git(root / "deck", "rev-parse", "HEAD~1")
    answer = {
        "verdict": "pass",
        "summary": "s",
        "reviewed_head": heads["demo"],
        "reviewed_repos": {"deck": heads["deck"]},
        "findings": [],
    }
    (tmp_path / "answers.json").write_text(json.dumps([answer]), encoding="utf-8")
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1", **fake_env)
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "review_run", "arguments": {"repos": {"deck": "HEAD"}}},
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO_ROOT / "plugin" / "bin" / "tsw_launch.py"), "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=root / "demo",
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "repos" in json.loads(proc.stdout)["result"]["content"][0]["text"]
    bad = run_tsw("review", "run", "--repo-head", "deck", "--json", env=env, cwd=root / "demo")
    assert bad.returncode != 0 and "invalid_input" in bad.stderr
    out = run_tsw(
        "review",
        "run",
        "--repo-base",
        f"deck={deck_base}",
        "--repo-head",
        "deck=HEAD",
        "--json",
        env=env,
        cwd=root / "demo",
    )
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert (result["verdict"], result["reviewed_repos"]) == ("pass", {"deck": heads["deck"]})
    meta = json.loads((home.root / "runs/T001/a1/review/r1-run.json").read_text(encoding="utf-8"))
    assert meta["repos"]["deck"] == {
        "head": heads["deck"],
        "base": deck_base,
        "worktree": str(root / "deck"),
    }
    h.run("self_check_failed", Caller("worker", "w-1", "m1"), task_id="T001", reason="new evidence")
    (tmp_path / "answers.json").write_text(json.dumps(["invalid", answer]), encoding="utf-8")
    args = {"repos": {"deck": {"head": heads["deck"], "base": deck_base}}}
    launched = mcp_call(args, env, root / "demo")
    failed = wait_job(launched, env, root / "demo")
    assert failed["outcome"] == "review.failed"
    retry = {
        "retry_of": failed["job_id"],
        "head": failed["head"],
        "repos": {"deck": {"head": "HEAD"}},
    }
    done = wait_job(mcp_call(retry, env, root / "demo"), env, root / "demo")
    assert done["round"] == 2 and done["reviewed_repos"] == {"deck": heads["deck"]}
