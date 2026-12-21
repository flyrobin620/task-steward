"""``tsw review run``: one recorded self-review round against an injected reviewer."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from tests.machine_harness import Harness
from tests.support import slack
from tsw.errors import ErrorCode, TswError
from tsw.home import Home
from tsw.host.identity import SESSION_ENV
from tsw.host.mcp import Server
from tsw.locks import FileLock
from tsw.machine.base import Caller
from tsw.review import run as review_run
from tsw.review.codex import ReviewRun
from tsw.review.jobs import Jobs

pytestmark = pytest.mark.use_case("UC-REVIEW-002")

WORKER = Caller("worker", "w-1", "m1")


class FakeReviewer:
    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, prompt: str, **options: Any) -> ReviewRun:
        self.calls.append({"prompt": prompt, **options})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return ReviewRun(
            thread_id=f"thread-{len(self.calls)}"
            if not options["resume_thread"]
            else options["resume_thread"],
            status="completed",
            final_message=text,
            model=options["model"],
        )


def result(head: str, *findings: dict[str, Any], verdict: str = "pass") -> dict[str, Any]:
    return {"verdict": verdict, "summary": "s", "reviewed_head": head, "findings": list(findings)}


HIGH = {"id": "F1", "severity": "high", "category": "correctness", "claim": "c", "evidence": "e"}


@pytest.fixture
def h(home: Home) -> Harness:
    # Any existing program will do: the reviewer itself is injected.
    return Harness(home, {"roles": {"reviewer": {"executable": sys.executable}}})


def live_worker(
    h: Harness,
    tmp_path: Path,
    workdir: Path | None = None,
    *,
    task_id: str = "T001",
    session: str = "w-1",
    reviewer: dict[str, str] | None = None,
) -> Path:
    h.register(task_id, kind="code" if workdir else "research", reviewer=reviewer or {})
    h.plan(task_id)
    if workdir is None:
        workdir = h.home.root / "work" / task_id / "a1"
        workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id=task_id, workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id=task_id, purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id=task_id,
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref=session,
        brief_delivered=True,
    )
    return workdir


def review(h: Harness, workdir: Path, **options: Any) -> dict[str, Any]:
    return review_run.run_round(h.home, {SESSION_ENV: "w-1"}, workdir, machine="m1", **options)


@pytest.mark.use_case("UC-REVIEW-007")
@pytest.mark.transition("T01")
def test_task_review_off_needs_a_single_use_authorization(h: Harness) -> None:
    source = h.source("T001", 1, "self_review:off", "关闭 T001 的自评审")
    for invalid in (
        None,
        {**source, "channel": "in-session"},
        {**source, "text": " "},
        {**source, "target": ["T002", 1, "self_review:off"]},
        {**source, "target": ["T001", True, "self_review:off"]},
        {**source, "target": ["T001", 1, "change"]},
    ):
        with pytest.raises(TswError) as error:
            h.register("T001", self_review="off", user_source=invalid)
        assert error.value.details["field"] == "user_source"
    assert not h.home.path("todo/T001.md").exists()
    for _ in range(2):
        h.register("T001", self_review="off", user_source=source, command_id="register-once")
    h.ledger.rebuild()
    assert h.task("T001")["self_review"] == "off"
    with pytest.raises(TswError) as reused:
        h.register(
            "T002",
            self_review="off",
            user_source={**source, "target": ["T002", 1, "self_review:off"]},
        )
    assert reused.value.details["reason"] == "source_reused"


@pytest.mark.use_case("UC-REVIEW-007")
@pytest.mark.transition("E07")
@pytest.mark.transition("T17")
@pytest.mark.transition("G-SUBMIT")
@pytest.mark.transition("G-ACCEPT")
def test_switch_self_review_with_an_existing_final_head(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = live_worker(h, tmp_path)
    brief = h.home.path("runs/T001/a1/brief.md")
    h.finalize(WORKER, "T001")
    initial = brief.read_bytes()
    change = {"task_id": "T001", "goal": "g", "acceptance": ["a"]}
    for mode in ("off", "inherit", "required"):
        with pytest.raises(TswError) as err:
            h.run(
                "task_update", **change, self_review=mode, user_source=h.source("T001", 1, "change")
            )
        assert err.value.details["field"] == "user_source"
    assert brief.read_bytes() == initial
    off = h.run(
        "task_update",
        **change,
        self_review="off",
        user_source=h.source("T001", 1, "self_review:off"),
    )["events"][0]["data"]
    assert off["brief"]["session_ref"] == "w-1" and off["previous_self_review"] is None
    assert "自评审：关闭（`task`）" in brief.read_text("utf-8")
    h.run("task_update", **change, user_source=h.source("T001", 2, "change"))
    h.ledger.rebuild()
    assert h.task("T001")["self_review"] == "off"
    jobs = Jobs(h.home, {SESSION_ENV: "w-1"}, directory, "m1")
    for launch in (lambda: review(h, directory, head="h1"), lambda: jobs.start(head="h1")):
        with pytest.raises(TswError) as refused:
            launch()
        assert refused.value.details == {
            "reason": "self_review_off",
            "source": "task",
            "mode": "off",
        }
    h.submit(WORKER, "T001")
    assert json.loads(h.task("T001")["submission"])["review"] == {"mode": "off", "source": "task"}
    assert len(h.query("SELECT * FROM review_rounds")) == 1
    h.run(
        "task_update",
        **change,
        self_review="required",
        user_source=h.source("T001", 3, "self_review:required"),
    )
    assert "自评审：开启（`task`）" in brief.read_text("utf-8")
    assert h.task("T001")["submission"] is None
    with pytest.raises(TswError) as stale:
        h.submit(WORKER, "T001")
    assert stale.value.details["reason"] == "invalid_substate"
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer(result("h1")))
    reviewed = review(h, directory, head="h1")
    assert reviewed["round"] == 2
    assert reviewed["self_review"] == {"mode": "required", "source": "task"}
    h.run("review_triage", WORKER, task_id="T001", round=2, items=[])
    h.run("review_decide", WORKER, task_id="T001", round=2, decision="finalize", head="h1")
    h.submit(WORKER, "T001")
    assert h.accept("T001")["events"][-1]["data"]["review"] == reviewed["self_review"]


@pytest.mark.use_case("UC-REVIEW-006")
@pytest.mark.transition("G-SUBMIT")
@pytest.mark.transition("G-ACCEPT")
def test_parallel_task_reviewers_survive_a_global_switch(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    astra = {"session": "codex-app-server", "model": "gpt-6.3-astra", "effort": "high"}
    neon = {"session": "copilot-cli", "model": "gemini-4-neon", "effort": "high"}
    first = live_worker(h, tmp_path, reviewer=astra)
    second = live_worker(h, tmp_path, task_id="T002", session="w-2", reviewer=neon)
    other = Caller("worker", "w-2", "m1")
    h.ledger.rebuild()
    both_open = Barrier(2, timeout=slack(30))

    class ConcurrentReviewer(FakeReviewer):
        def __call__(self, prompt: str, **options: Any) -> ReviewRun:
            both_open.wait()
            return super().__call__(prompt, **options)

    codex = ConcurrentReviewer(result("draft"))
    copilot = ConcurrentReviewer(result("draft"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", codex)
    monkeypatch.setitem(review_run.REVIEWERS, "copilot-cli", copilot)
    monkeypatch.setitem(review_run.EXECUTABLES, "copilot-cli", lambda command: command)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                review_run.run_round,
                h.home,
                {SESSION_ENV: session},
                cwd,
                machine="m1",
                head="draft",
            )
            for session, cwd in (("w-1", first), ("w-2", second))
        ]
        for future in futures:
            assert future.result()["verdict"] == "pass"
    for task_id, caller, fake, choice in (
        ("T001", WORKER, codex, astra),
        ("T002", other, copilot, neon),
    ):
        assert json.loads(h.task(task_id)["reviewer"]) == choice
        call = fake.calls[0]
        assert (call["model"], call["effort"]) == (choice["model"], "high")
        assert call["executable"] == (sys.executable if task_id == "T001" else None)
        h.run("review_triage", caller, task_id=task_id, round=1, items=[])
        h.run("review_decide", caller, task_id=task_id, round=1, decision="finalize", head="draft")

    changed = Harness(
        h.home, {"roles": {"reviewer": {"session": "claude-headless", "model": "sonnet"}}}
    )
    changed.ledger.rebuild()
    for task_id, caller in (("T001", WORKER), ("T002", other)):
        changed.submit(caller, task_id, "draft")
        changed.accept(task_id, "draft")
        assert changed.status(task_id) == "done"


@pytest.mark.use_case("UC-REVIEW-006")
def test_default_review_still_counts_after_global_switch(h: Harness, tmp_path: Path) -> None:
    live_worker(h, tmp_path)
    registered = next(e for e in h.ledger.storage.read() if e.type == "task.registered")
    assert "reviewer" not in registered.data
    with pytest.raises(TswError, match="配置不符"):
        h.run(
            "review_start",
            WORKER,
            task_id="T001",
            head="h1",
            reviewer={"session": "codex-app-server", "model": "another"},
        )
    assert not h.query("SELECT * FROM review_rounds")
    h.finalize(WORKER, "T001")
    changed = Harness(h.home, {"roles": {"reviewer": {"session": "copilot-cli"}}})
    changed.ledger.rebuild()
    assert json.loads(changed.task("T001")["reviewer"]) == {}
    changed.submit(WORKER, "T001")
    changed.accept("T001")


@pytest.mark.use_case("UC-REVIEW-006")
@pytest.mark.transition("E07")
def test_task_update_replaces_keeps_and_clears_reviewer(h: Harness, tmp_path: Path) -> None:
    live_worker(h, tmp_path, reviewer={"model": "gpt-6.3-astra"})
    brief = h.home.path("runs/T001/a1/brief.md")
    assert "model `gpt-6.3-astra`（任务指定）" in brief.read_text("utf-8")
    h.run(
        "review_start", WORKER, task_id="T001", head="h1", reviewer={"session": "codex-app-server"}
    )
    for revision, fields, expected in (
        (1, {"reviewer": {"effort": "high"}}, {"effort": "high"}),
        (2, {}, {"effort": "high"}),
        (3, {"reviewer": {}}, {}),
    ):
        h.run(
            "task_update",
            task_id="T001",
            goal="g",
            acceptance=["a"],
            user_source=h.source("T001", revision, "change"),
            **fields,
        )
        h.ledger.rebuild()
        row = h.task("T001")
        assert json.loads(row["reviewer"]) == expected
        assert row["cycle"] == revision + 1
        text = brief.read_text("utf-8")
        assert "model `gpt-6-astra`（全局默认）" in text
        assert ("effort `high`（任务指定）" in text) == bool(expected)


@pytest.mark.use_case("UC-REVIEW-006")
def test_new_model_does_not_resume_the_old_thread(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = live_worker(h, tmp_path)
    fake = FakeReviewer(result("d1"), result("d2"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    review(h, cwd, head="d1")
    h.run("review_triage", WORKER, task_id="T001", round=1, items=[])
    h.run("review_decide", WORKER, task_id="T001", round=1, decision="finalize", head="d1")
    h.run("self_check_failed", WORKER, task_id="T001", reason="补审")
    Harness(
        h.home, {"roles": {"reviewer": {"model": "gpt-6.3-astra", "executable": sys.executable}}}
    )
    assert review(h, cwd, head="d2")["verdict"] == "pass"
    assert h.task("T001")["cycle"] == 1
    assert fake.calls[1]["resume_thread"] is None
    assert fake.calls[1]["model"] == "gpt-6.3-astra"
    assert "第 2 轮评审（新线程）" in fake.calls[1]["prompt"]


def test_review_status_does_not_wait_for_a_pending_tool_list_notification(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = live_worker(h, tmp_path)
    server = Server(h.home, {SESSION_ENV: "w-1"}, cwd)
    server.machine = "m1"
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    def blocked() -> list[dict[str, Any]]:
        pytest.fail("review response waited for list_changes")

    monkeypatch.setattr(server, "list_changes", blocked)
    replies = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "review_status", "arguments": {}},
        }
    )
    assert json.loads(replies[0]["result"]["content"][0]["text"])["status"] == "idle"


def test_abandoned_start_does_not_open_a_round_or_allow_a_late_launch(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    jobs = Jobs(h.home, {SESSION_ENV: "w-1"}, workdir, "m1")

    def lost_launch(*args: object) -> None:
        pass

    monkeypatch.setattr("tsw.review.jobs._spawn", lost_launch)
    assert jobs.status()["status"] == "idle"
    first = jobs.start(head="draft")
    assert jobs.start(head="draft", notes="more") == first
    with pytest.raises(TswError, match="续查"):
        review(h, workdir, head="draft")
    with pytest.raises(TswError, match="其他评审范围"):
        jobs.start(head="another")
    with pytest.raises(TswError, match="过期"):
        jobs.status("other")
    monkeypatch.setattr("tsw.review.jobs.time.time", lambda: 10**12)
    failed = jobs.status()
    assert failed["status"] == "failed" and "outcome" not in failed
    second = jobs.start(head="draft")
    assert second["job_id"] != first["job_id"]
    h.run(
        "task_update",
        task_id="T001",
        goal="新目标",
        acceptance=["新验收"],
        user_source=h.source("T001", 1, "change"),
    )
    assert jobs.status(second["job_id"])["status"] == "superseded"
    assert jobs.start(head="draft")["cycle"] == 2
    assert not any(e.type == "review.started" for e in h.ledger.storage.read())


def test_failed_launch_and_cli_retries_do_not_share_a_stale_receipt(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = live_worker(h, tmp_path)
    jobs = Jobs(h.home, {SESSION_ENV: "w-1"}, cwd, "m1")

    def refused(*args: object) -> None:
        raise OSError("launch failed")

    monkeypatch.setattr("tsw.review.jobs._spawn", refused)
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer("bad", "bad", "bad"))
    launch = jobs.start(head="draft")
    assert launch["status"] == "failed" and "outcome" not in launch
    assert review(h, cwd, head="draft")["outcome"] == "review.failed"
    assert jobs.status()["status"] == "idle"
    failed_retry = jobs.start()
    assert "launch failed" in jobs.status(failed_retry["job_id"])["error"]
    assert events(h).count("review.failed") == 1
    assert review(h, cwd)["outcome"] == "review.failed"
    assert jobs.status()["status"] == "idle"
    assert review(h, cwd)["outcome"] == "review.unavailable"
    with pytest.raises(TswError) as unavailable:
        jobs.start()
    assert unavailable.value.details["reason"] == "review.unavailable"


def test_a_round_is_recorded_with_its_request_and_result(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    fake = FakeReviewer(result("draft-1", HIGH, verdict="changes_requested"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    out = review(h, workdir, head="draft-1", notes="已运行 demo 校验")
    assert (out["round"], out["verdict"], out["blocking"]) == (1, "changes_requested", ["F1"])
    folder = h.home.root / "runs" / "T001" / "a1" / "review"
    request = (folder / "r1-request.md").read_text(encoding="utf-8")
    assert "第 1 轮评审（新线程）" in request and "已运行 demo 校验" in request
    assert '"reviewed_head":"draft-1"' in request
    assert json.loads((folder / "r1.json").read_text(encoding="utf-8"))["findings"][0]["id"] == "F1"
    meta = json.loads((folder / "r1-run.json").read_text(encoding="utf-8"))
    assert (meta["thread_id"], meta["model"], meta["resumed"]) == ("thread-1", "gpt-6-astra", None)
    assert fake.calls[0]["cwd"] == workdir and fake.calls[0]["effort"] == "medium"
    types = [e.type for e in h.ledger.storage.read()]
    assert types[-2:] == ["review.started", "review.completed"]
    assert h.task("T001")["substate"] == "triaging"


def test_the_next_round_resumes_the_thread_with_the_triage(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    fake = FakeReviewer(
        result("draft-1", HIGH, verdict="changes_requested"), result("draft-2", verdict="pass")
    )
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    review(h, workdir, head="draft-1")
    h.run(
        "review_triage",
        WORKER,
        task_id="T001",
        round=1,
        items=[{"finding": "F1", "action": "fix"}],
    )
    h.run("review_decide", WORKER, task_id="T001", round=1, decision="iterate", head="draft-1")
    out = review(h, workdir, head="draft-2")
    assert out["reviewed_head"] == "draft-2"
    assert fake.calls[1]["resume_thread"] == "thread-1"
    prompt = fake.calls[1]["prompt"]
    assert "第 2 轮增量评审" in prompt and "F1（high）：fix" in prompt


def test_unusable_answers_are_recorded_as_failed_rounds(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    fake = FakeReviewer(
        "我觉得没问题",
        {"verdict": "fine"},
        TswError(ErrorCode.UNAVAILABLE, "codex app-server 无响应", reason="reviewer_timeout"),
    )
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    first = review(h, workdir, head="d1")
    assert (first["ok"], first["outcome"]) == (False, "review.failed")
    raw = h.home.root / "runs" / "T001" / "a1" / "review" / "r1-raw.txt"
    assert raw.read_text(encoding="utf-8") == "我觉得没问题"
    second = review(h, workdir, head="d1")
    assert "契约" in second["error"]
    third = review(h, workdir, head="d1")
    assert third["outcome"] == "review.unavailable"  # retry_limit (2) used up
    assert "reviewer_timeout" in third["error"]


def test_only_the_bound_worker_in_its_directory_may_review(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer())
    for env, cwd, reason in (
        ({SESSION_ENV: "orch-1"}, h.home.root, "role_denied"),
        ({SESSION_ENV: "w-1"}, tmp_path, "cwd_mismatch"),
    ):
        with pytest.raises(TswError) as denied:
            review_run.run_round(h.home, env, cwd, head="d1", machine="m1")
        assert denied.value.details["reason"] == reason
    monkeypatch.delitem(review_run.REVIEWERS, "codex-app-server")
    with pytest.raises(TswError) as missing:
        review(h, workdir, head="d1")
    assert missing.value.code is ErrorCode.UNSUPPORTED
    assert [e.type for e in h.ledger.storage.read()][-1] != "review.started"


@pytest.mark.use_case("UC-HOST-001")
def test_dispatching_a_research_task_creates_its_work_directory(h: Harness) -> None:
    h.register("T001", kind="research")
    h.plan("T001")
    server = Server(h.home, {SESSION_ENV: "orch-1"}, h.home.root)
    server.machine = "m1"
    workdir = h.home.root / "work" / "T001" / "a1"
    server.call("task_dispatch", {"task_id": "T001", "workdir": str(workdir), "user_turn": True})
    assert workdir.is_dir()


def git_repo(path: Path) -> tuple[str, str]:
    """A repository whose main has one commit and whose task branch adds one: (base, head)."""
    path.mkdir(parents=True)

    def run(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    run("init", "-q", "-b", "main")
    for key, value in (
        ("user.name", "t"),
        ("user.email", ""),  # git accepts an empty address; the repo is throwaway
        ("core.autocrlf", "false"),
        ("core.safecrlf", "false"),
    ):
        run("config", key, value)
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    run("add", "a.txt")
    run("commit", "-q", "-m", "base")
    base = run("rev-parse", "HEAD")
    run("checkout", "-q", "-b", "task")
    (path / "b.txt").write_text("b\n", encoding="utf-8")
    run("add", "b.txt")
    run("commit", "-q", "-m", "work")
    return base, run("rev-parse", "HEAD")


def events(h: Harness) -> list[str]:
    return [e.type for e in h.ledger.storage.read()]


def test_git_scope_is_checked_before_the_round_opens(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "repo"
    base, head = git_repo(workdir)
    live_worker(h, tmp_path, workdir)
    fake = FakeReviewer(result(head[:7]))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    for bad, reason in (
        ({"base": f"--output={tmp_path / 'outside.txt'}"}, "invalid_base"),
        ({"base": "no-such-ref"}, "invalid_base"),
        ({"head": "-p"}, "invalid_head"),
    ):
        with pytest.raises(TswError) as refused:
            review(h, workdir, **bad)
        assert refused.value.details["reason"] == reason
    assert not (tmp_path / "outside.txt").exists()
    assert "review.started" not in events(h)
    out = review(h, workdir)  # base defaults to where the task branch left main
    assert out["reviewed_head"] == head  # the abbreviation resolves to this round's commit
    meta = h.home.root / "runs" / "T001" / "a1" / "review" / "r1-run.json"
    assert json.loads(meta.read_text(encoding="utf-8"))["base"] == base
    assert f"git diff {base}..{head}" in fake.calls[0]["prompt"]


def test_a_failed_round_is_retried_on_its_recorded_scope(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "repo"
    base, head = git_repo(workdir)
    live_worker(h, tmp_path, workdir)
    fake = FakeReviewer(FileNotFoundError("codex.exe"), result(head))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    first = review(h, workdir, base=base)
    assert first["outcome"] == "review.failed" and "FileNotFoundError" in first["error"]
    with pytest.raises(TswError) as moved:
        review(h, workdir, base=head)  # not the base this round was opened with
    assert moved.value.details["reason"] == "retry_scope_mismatch"
    out = review(h, workdir)  # no options: the recorded base and head are used
    assert out["round"] == 1 and out["verdict"] == "pass"
    assert f"git diff {base}..{head}" in fake.calls[1]["prompt"]


def test_a_reviewer_that_names_another_head_fails_the_round(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    fake = FakeReviewer(result("draft-1"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    out = review(h, workdir, head="draft-10")
    assert out["outcome"] == "review.failed" and "draft-1" in out["error"]


def test_one_round_at_a_time_and_a_missing_reviewer_opens_none(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h, tmp_path)
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer(result("d1")))
    lock = FileLock(h.home.locks_dir / "review-T001-a1.lock", timeout=0)
    with lock, pytest.raises(TswError) as busy:
        review(h, workdir, head="d1")
    assert busy.value.details["reason"] == "review_in_progress"
    with lock, pytest.raises(TswError) as async_busy:
        Jobs(h.home, {SESSION_ENV: "w-1"}, workdir, "m1").start(head="d1")
    assert async_busy.value.details["reason"] == "review_in_progress"
    Harness(h.home, {"roles": {"reviewer": {"executable": str(tmp_path / "nope.exe")}}})
    with pytest.raises(TswError) as missing:
        review(h, workdir, head="d1")
    assert missing.value.details["reason"] == "reviewer_unavailable"
    assert "review.started" not in events(h)


def test_every_request_carries_the_current_requirements(h: Harness, tmp_path: Path) -> None:
    live_worker(h, tmp_path)
    task = {**h.task("T001"), "revision": 2, "goal": "NEW_GOAL", "acceptance": '["NEW_ACC"]'}
    previous = {"round": 1, "reviewed_head": "d1", "cycle": 1, "findings": []}
    incremental = review_run.render_request(
        h.home,
        h.config,
        task,
        workdir=tmp_path,
        is_git=False,
        round_no=2,
        head="d2",
        base=None,
        notes=None,
        previous=previous,
    )
    assert "增量评审" in incremental and "NEW_GOAL" in incremental and "NEW_ACC" in incremental
    fresh = review_run.render_request(
        h.home,
        h.config,
        task,
        workdir=tmp_path,
        is_git=False,
        round_no=3,
        head="d3",
        base=None,
        notes=None,
        previous=None,
        superseded=True,
    )
    assert "需求已变更为 revision 2" in fresh and "新线程" in fresh


def test_a_round_opened_directly_is_checked_before_git_sees_its_scope(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "repo"
    _, head = git_repo(workdir)
    live_worker(h, tmp_path, workdir)
    fake = FakeReviewer()
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    outside = tmp_path / "outside.txt"
    h.run(
        "review_start",
        WORKER,
        task_id="T001",
        head=head,
        base=f"--output={outside}",
        reviewer={"session": "codex-app-server", "model": "gpt-6-astra"},
    )
    out = review(h, workdir)  # retries the open round
    assert out["outcome"] == "review.failed" and "不调用评审器" in out["error"]
    assert fake.calls == [] and not outside.exists()
