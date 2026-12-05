"""Archiving review threads when the worker submits, and ``tsw review threads`` (DN042).

The reviewers and the hosts' thread lists are injected; the ledger, the projection, the review
records under ``runs/`` and the review locks are real.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import Harness
from tests.support import slack
from tsw.config import load_config
from tsw.direct import SESSION_MARKERS
from tsw.errors import TswError
from tsw.home import Home
from tsw.host.identity import SESSION_ENV
from tsw.host.mcp import Server
from tsw.locks import FileLock
from tsw.machine.base import Caller
from tsw.review import run as review_run
from tsw.review import threads
from tsw.review.codex import ReviewRun

pytestmark = pytest.mark.use_case("UC-REVIEW-005")

WORKER = Caller("worker", "w-1", "m1")
HIGH = {"id": "F1", "severity": "high", "category": "correctness", "claim": "c", "evidence": "e"}


class FakeReviewer:
    """Answers each round in turn, on a new thread or the one it is asked to continue."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.started = 0

    def __call__(self, prompt: str, **options: Any) -> ReviewRun:
        if not options["resume_thread"]:
            self.started += 1
        thread = options["resume_thread"] or f"thread-{self.started}"
        text = json.dumps(self.answers.pop(0), ensure_ascii=False)
        return ReviewRun(thread, "completed", text, options["model"])


class Archiver:
    def __init__(self, **outcomes: tuple[str, str | None]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, ids: list[str], *, executable: str | None = None) -> Any:
        self.calls.append((list(ids), executable))
        return {t: self.outcomes.get(t, ("archived", None)) for t in ids}


def result(head: str, *findings: dict[str, Any], verdict: str = "pass") -> dict[str, Any]:
    return {"verdict": verdict, "summary": "s", "reviewed_head": head, "findings": list(findings)}


@pytest.fixture
def h(home: Home) -> Harness:
    return Harness(home, {"roles": {"reviewer": {"executable": sys.executable}}})


def live_worker(h: Harness, task_id: str = "T001") -> Path:
    h.register(task_id, kind="research")
    h.plan(task_id)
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
        session_ref=f"w-{task_id}",
        brief_delivered=True,
    )
    return workdir


def two_rounds(h: Harness, workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 1 asks for a fix, round 2 continues the same thread and passes; then finalize."""
    reviewer = FakeReviewer(result("d1", HIGH, verdict="changes_requested"), result("d2"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", reviewer)
    session = {SESSION_ENV: "w-T001"}
    worker = Caller("worker", "w-T001", "m1")
    review_run.run_round(h.home, session, workdir, machine="m1", head="d1")
    h.run(
        "review_triage", worker, task_id="T001", round=1, items=[{"finding": "F1", "action": "fix"}]
    )
    h.run("review_decide", worker, task_id="T001", round=1, decision="iterate", head="d1")
    review_run.run_round(h.home, session, workdir, machine="m1", head="d2")
    h.run("review_triage", worker, task_id="T001", round=2, items=[])
    h.run("review_decide", worker, task_id="T001", round=2, decision="finalize", head="d2")


def submit_over_mcp(h: Harness, workdir: Path) -> dict[str, Any]:
    (workdir / "result.md").write_text("# 报告", encoding="utf-8")
    (workdir / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    server = Server(h.home, {SESSION_ENV: "w-T001"}, workdir)
    server.machine = "m1"
    return server.call(
        "submit",
        {
            "head": "d2",
            "report_md": "work/T001/a1/result.md",
            "report_html": "work/T001/a1/result.html",
            "worktree_clean": True,
        },
    )


def state(h: Harness, task_id: str = "T001") -> dict[str, Any]:
    path = h.home.root / "runs" / task_id / "a1" / "review" / threads.THREADS_FILE
    return json.loads(path.read_text(encoding="utf-8"))["threads"]


def test_submitting_archives_the_attempts_review_threads(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h)
    two_rounds(h, workdir, monkeypatch)
    archiver = Archiver()
    monkeypatch.setitem(threads.ARCHIVERS, "codex-app-server", archiver)
    # Nothing is archived while the attempt may still continue its thread.
    assert archiver.calls == []
    out = submit_over_mcp(h, workdir)
    assert h.task("T001")["status"] == "verifying"
    # Both rounds used one thread, archived once with the command line that started it.
    assert archiver.calls == [(["thread-1"], sys.executable)]
    assert out["review_threads"]["counts"] == {"archived": 1}
    assert out["review_threads"]["file"] == "runs/T001/a1/review/threads.json"
    assert state(h)["thread-1"] | {"at": None} == {
        "session": "codex-app-server",
        "rounds": [1, 2],
        "status": "archived",
        "at": None,
    }
    # Archiving is not task state: no ledger event for it.
    types = [e.type for e in h.ledger.storage.read()]
    assert not any("archive" in t for t in types)


def test_a_failed_archive_never_fails_the_submission_and_is_retried_alone(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = live_worker(h)
    two_rounds(h, workdir, monkeypatch)

    def broken(ids: list[str], *, executable: str | None = None) -> Any:
        raise OSError("codex is gone")

    monkeypatch.setitem(threads.ARCHIVERS, "codex-app-server", broken)
    out = submit_over_mcp(h, workdir)
    assert h.task("T001")["status"] == "verifying"
    assert out["review_threads"]["counts"] == {"failed": 1}
    assert "codex is gone" in out["review_threads"]["failed"][0]["error"]
    assert "tsw review threads" in out["review_threads"]["next"]
    # Called again (a repeated submit), only the failed thread is tried, and then left alone.
    archiver = Archiver(**{"thread-1": ("not_found", "no rollout found for thread id thread-1")})
    again = threads.archive_attempt(h.home, "T001", "a1", archivers={"codex-app-server": archiver})
    assert again["counts"] == {"not_found": 1} and archiver.calls == [
        (["thread-1"], sys.executable)
    ]
    threads.archive_attempt(h.home, "T001", "a1", archivers={"codex-app-server": archiver})
    assert len(archiver.calls) == 1


def test_a_blocked_round_is_archived_when_the_user_turned_self_review_off(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F4: a blocked round is not in the submission's evidence once self-review is off,
    yet its thread belongs to the submitted cycle and is archived."""
    workdir = live_worker(h)
    blocked = FakeReviewer(result("d2", verdict="blocked"))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", blocked)
    review_run.run_round(h.home, {SESSION_ENV: "w-T001"}, workdir, machine="m1", head="d2")
    settings = h.home.path("config/task-steward.json")
    values = json.loads(settings.read_text(encoding="utf-8"))
    values["review"] = {"self_review": "off"}
    settings.write_text(json.dumps(values), encoding="utf-8")
    archiver = Archiver()
    monkeypatch.setitem(threads.ARCHIVERS, "codex-app-server", archiver)
    out = submit_over_mcp(h, workdir)
    assert out["events"][0]["data"]["submission"]["rounds"] == []
    assert out["review_threads"]["counts"] == {"archived": 1}
    assert archiver.calls == [(["thread-1"], sys.executable)]


def test_a_replayed_submission_archives_only_its_own_rounds(h: Harness) -> None:
    """A submit answered again from the ledger after a return (T17) opened a new cycle: the new
    cycle's thread may still be continued and is left alone."""
    folder = h.home.root / "runs" / "T001" / "a1" / "review"
    write_round(folder, 1, "codex-app-server", "old")
    write_round(folder, 2, "codex-app-server", "old")
    write_round(folder, 3, "codex-app-server", "new")  # the next cycle, not submitted yet
    write_round(h.home.root / "runs" / "T001" / "a2" / "review", 1, "codex-app-server", "a2")
    submitted = {
        "type": "worker.submitted",
        "task_id": "T001",
        "data": {"submission": {"rounds": [1, 2], "report": {"md_path": "runs/T001/a1/result.md"}}},
    }
    archiver = Archiver()
    out = threads.after_tool(
        h.home,
        "submit",
        {"duplicate": True, "events": [submitted]},
        archivers={"codex-app-server": archiver},
    )
    assert out is not None and out["counts"] == {"archived": 1}
    assert archiver.calls == [(["old"], None)]
    assert set(state(h)) == {"old"}


def test_one_archiving_per_attempt_at_a_time(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """PR #105 review: the threads file is read and written back under the attempt's lock, so
    two archivings of one attempt never overwrite each other's outcome."""
    folder = h.home.root / "runs" / "T001" / "a1" / "review"
    write_round(folder, 1, "codex-app-server", "t-1")
    monkeypatch.setattr(threads, "ARCHIVE_LOCK_SECONDS", 0.0)
    archiver = Archiver()
    use = {"codex-app-server": archiver}
    held = FileLock(h.home.locks_dir / "review-threads-T001-a1.lock", timeout=0)
    with held, pytest.raises(TswError):
        threads.archive_attempt(h.home, "T001", "a1", archivers=use)
    assert archiver.calls == [] and not (folder / threads.THREADS_FILE).exists()
    assert threads.archive_attempt(h.home, "T001", "a1", archivers=use)["counts"] == {"archived": 1}


def write_round(folder: Path, round_no: int, session: str, thread: str | None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"round": round_no, "session": session, "thread_id": thread, "executable": None}
    (folder / f"r{round_no}-run.json").write_text(json.dumps(meta), encoding="utf-8")


def test_reviewers_without_an_archive_are_recorded_and_never_called(h: Harness) -> None:
    folder = h.home.root / "runs" / "T009" / "a1" / "review"
    write_round(folder, 1, "claude-headless", "s-1")
    write_round(folder, 2, "claude-headless", "s-1")
    write_round(folder, 3, "copilot-cli", "c-1")  # the reviewer was changed: a new session
    write_round(folder, 4, "codex-app-server", None)  # a round that failed before its thread
    write_round(folder, 5, "codex-app-server", "x-1")
    (folder / "r10-run.json").write_text("not json", encoding="utf-8")
    archiver = Archiver()
    out = threads.archive_attempt(h.home, "T009", "a1", archivers={"codex-app-server": archiver})
    assert out["counts"] == {"none": 2, "archived": 1}
    # No recorded command line that still exists: the reviewer's own on PATH.
    assert archiver.calls == [(["x-1"], None)]
    assert state(h, "T009")["s-1"]["rounds"] == [1, 2]
    assert threads.archive_attempt(h.home, "T404", "a1")["counts"] == {}


def thread(
    thread_id: str, cwd: Path | str, *, updated: float, originator: str = "tsw-review"
) -> dict[str, Any]:
    return {
        "id": thread_id,
        "originator": originator,
        "cwd": str(cwd),
        "createdAt": int(updated) - 60,
        "updatedAt": int(updated),
    }


class Listing:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.archived: set[str] = set()

    def __call__(self, *, archived: bool, executable: str | None = None) -> list[dict[str, Any]]:
        return [r for r in self.rows if (r["id"] in self.archived) == archived]

    def archive(self, ids: list[str], *, executable: str | None = None) -> Any:
        self.archived.update(i for i in ids if i != "t-fail")
        return {i: ("failed", "refused") if i == "t-fail" else ("archived", None) for i in ids}


def test_review_threads_lists_and_archives_only_threads_no_round_may_continue(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 2_000_000_000.0
    old = now - 86_400
    t1 = live_worker(h)
    two_rounds(h, t1, monkeypatch)
    monkeypatch.setitem(
        threads.ARCHIVERS, "codex-app-server", Archiver(**{"thread-1": ("failed", "x")})
    )
    submit_over_mcp(h, t1)  # T001 submitted; its thread failed to archive
    t2 = live_worker(h, "T002")  # T002 still in progress
    write_round(h.home.root / "runs" / "T002" / "a1" / "review", 1, "codex-app-server", "t-busy")
    listing = Listing(
        [
            thread("thread-1", tmp_path / "elsewhere", updated=now),  # recorded by T001's rounds
            thread("t-busy", t2, updated=old),  # T002 may still continue it
            thread("t-cwd", "\\\\?\\" + str(t1 / "repo"), updated=now),  # T001's folder, unrecorded
            thread("t-old", tmp_path / "live-run/data/work/T004/a1", updated=old),
            thread("t-fail", tmp_path / "live-run/data/work/T005/a1", updated=old),
            thread("t-recent", tmp_path / "other-home/work/T001/a1", updated=now - 60),
            thread("t-user", t1, updated=old, originator="Codex Desktop"),
        ]
    )
    config = load_config(h.home)
    listed = threads.sweep(
        h.home, config, archive=False, listers={"codex-app-server": listing}, now=now
    )
    by_id = {t["thread_id"]: t for t in listed["threads"]}
    assert set(by_id) == {"thread-1", "t-busy", "t-cwd", "t-old", "t-fail", "t-recent"}
    assert (by_id["thread-1"]["task_id"], by_id["thread-1"]["task_status"]) == ("T001", "verifying")
    assert by_id["t-cwd"]["task_id"] == "T001" and by_id["t-cwd"]["skip"] is None
    assert "尚未提交" in by_id["t-busy"]["skip"]
    assert "分钟内更新过" in by_id["t-recent"]["skip"]
    assert by_id["t-old"]["task_id"] is None and by_id["t-old"]["skip"] is None
    assert (listed["to_archive"], listed["skipped"]) == (4, 2)
    groups = {g["task_id"]: (g["threads"], g["skip"]) for g in listed["groups"]}
    assert groups == {"T001": (2, 0), "T002": (1, 1), None: (3, 1)}
    assert listing.archived == set()  # listing changes nothing

    # A round running in T001 holds its review lock: its threads are left alone.
    with FileLock(h.home.locks_dir / "review-T001-a1.lock", timeout=0):
        held = threads.sweep(
            h.home, config, archive=False, listers={"codex-app-server": listing}, now=now
        )
    assert "评审锁" in {t["thread_id"]: t for t in held["threads"]}["thread-1"]["skip"]

    # Archiving needs the list the user confirmed.
    with pytest.raises(TswError) as refused:
        threads.sweep(h.home, config, archive=True, listers={"codex-app-server": listing}, now=now)
    assert refused.value.details["reason"] == "invalid_input"

    # Meanwhile T002 was submitted elsewhere and t-busy became archivable: the user never saw it
    # as one to archive, so it stays. t-recent, confirmed by mistake, is still too recent.
    confirmed = [t["thread_id"] for t in listed["threads"] if not t["skip"]] + ["t-recent"]
    later = Listing([*listing.rows])
    later.rows[1] = thread("t-busy", tmp_path / "elsewhere", updated=old)
    done = threads.sweep(
        h.home,
        config,
        archive=True,
        confirmed=confirmed,
        listers={"codex-app-server": later},
        archivers={"codex-app-server": later.archive},
        now=now,
    )
    assert done["result"] == {"archived": 3, "not_found": 0, "failed": 1, "unconfirmed": 0}
    assert done["failed"] == [{"thread_id": "t-fail", "error": "refused"}]
    assert later.archived == {"thread-1", "t-cwd", "t-old"}
    assert [d["thread_id"] for d in done["dropped"]] == ["t-recent"]
    assert "分钟内更新过" in done["dropped"][0]["reason"]


def test_a_failed_read_back_keeps_the_archive_results(h: Harness, tmp_path: Path) -> None:
    """PR #105 review: the archive requests were made; a failed confirmation reports them as
    unconfirmed instead of losing them."""
    listing = Listing([thread("t-1", tmp_path / "x", updated=1.0)])

    def flaky(*, archived: bool, executable: str | None = None) -> list[dict[str, Any]]:
        if archived:
            raise OSError("codex went away")
        return listing(archived=False)

    done = threads.sweep(
        h.home,
        load_config(h.home),
        archive=True,
        confirmed=["t-1"],
        listers={"codex-app-server": flaky},
        archivers={"codex-app-server": listing.archive},
        now=2_000_000_000.0,
    )
    assert done["result"] == {"archived": 0, "not_found": 0, "failed": 0, "unconfirmed": 1}
    assert done["unconfirmed"] == ["t-1"] and "codex went away" in done["confirm_error"]


def test_review_threads_lists_nothing_when_the_tasks_cannot_be_read(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Fault injection: the projection cannot be read. A local thread must not then be judged
    # by its age alone (it may belong to a task still under review).
    workdir = live_worker(h)
    listing = Listing([thread("t-1", workdir, updated=1.0)])

    def broken(self: Any) -> Any:
        raise OSError("projection locked")

    monkeypatch.setattr(threads.Ledger, "view", broken)
    with pytest.raises(TswError) as failed:
        threads.sweep(
            h.home, load_config(h.home), archive=False, listers={"codex-app-server": listing}
        )
    assert failed.value.details["reason"] == "ledger_unavailable"
    assert listing.archived == set()


def test_review_threads_says_when_the_reviewer_has_no_archive(h: Harness) -> None:
    out = threads.sweep(h.home, load_config(h.home), archive=True, session="copilot-cli")
    assert out["supported"] is False


def test_any_session_may_list_review_threads_but_only_the_terminal_archives(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.component.hosts.claude_code.test_host import guard, worker_task  # noqa: PLC0415
    from tsw.cli import main as cli_main  # noqa: PLC0415

    h = Harness(home)
    session, workdir = worker_task(h, tmp_path)
    listing = {"tool_name": "Bash", "tool_input": {"command": "tsw review threads"}}
    assert guard(h, session, workdir, **listing).run("PreToolUse") is None
    # The hook refuses archiving in every session, ahead of the command's own check (T379, T371):
    # with any tsw entry point, and with an abbreviation argparse would take (``--arch``), but not
    # an interpreter's own ``--`` or what follows tsw's ``--``.
    launcher = "python -- plugin/bin/tsw_launch.py"
    entries = ("tsw", "python -m tsw", launcher, "python -X utf8 -- plugin/bin/tsw_launch.py")
    for entry, flag in [(e, "--archive") for e in entries] + [("tsw", "--arch"), ("tsw", "--a")]:
        archiving = {
            "tool_name": "Bash",
            "tool_input": {"command": f"{entry} review threads {flag} --thread t"},
        }
        for who, where in ((session, workdir), ("orch-1", h.home.root)):
            refused = guard(h, who, where, **archiving).run("PreToolUse")
            assert refused is not None, (entry, flag, who)
            assert refused["hookSpecificOutput"]["permissionDecision"] == "deny"
            reason = refused["hookSpecificOutput"]["permissionDecisionReason"]
            assert "review threads --archive" in reason
    separated = "tsw review threads -- --archive"
    after_separator = {"tool_name": "Bash", "tool_input": {"command": separated}}
    assert guard(h, session, workdir, **after_separator).run("PreToolUse") is None
    assert guard(h, "orch-1", h.home.root, **listing).run("PreToolUse") is None
    calls: list[bool] = []

    def sweep(home: Home, config: Any, *, archive: bool, confirmed: Any) -> dict[str, Any]:
        calls.append(archive)
        return {}

    monkeypatch.setattr(threads, "sweep", sweep)
    for marker in SESSION_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.setenv(SESSION_ENV, session)
    monkeypatch.chdir(workdir)
    home_arg = ["--home", str(h.home.root)]
    archive = [*home_arg, "review", "threads", "--archive", "--thread", "t", "--json"]
    assert cli_main([*home_arg, "review", "threads", "--json"]) == 0
    assert cli_main(archive) != 0
    assert calls == [False]  # the worker's archive was refused before any thread was touched
    # The main session lists, but archiving is the user's own in a terminal (T379, CC030 §2).
    monkeypatch.setenv(SESSION_ENV, "orch-1")
    monkeypatch.chdir(h.home.root)
    assert cli_main([*home_arg, "review", "threads", "--json"]) == 0
    capsys.readouterr()
    assert cli_main(archive) != 0
    refused = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert refused["details"]["reason"] == "host_session_cli"
    terminal = refused["details"]["terminal_command"]
    assert terminal.startswith("tsw review threads --archive --home ")
    assert terminal.endswith("--thread t")
    assert calls == [False, False]
    # A session that only says it is one (no session ID) is refused as well; a terminal runs it.
    monkeypatch.delenv(SESSION_ENV)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert cli_main(archive) != 0
    monkeypatch.delenv("CLAUDECODE")
    assert cli_main(archive) == 0
    assert calls == [False, False, True]


def test_the_terminal_command_reads_back_unchanged_in_powershell(tmp_path: Path) -> None:
    # Real PowerShell (the app's Run button types into it; CI runs on Windows): a stand-in
    # ``tsw`` function prints the arguments it received, one per line.
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    from tsw.cli import archive_terminal_command  # noqa: PLC0415

    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell is not None, "PowerShell is required for this test"
    home = tmp_path / "A&B $HOME"
    listing = tmp_path / "it's;1.json"
    # PowerShell also takes the typographic single quotes for quotes (PR #109 review).
    threads_ = ["t-1", "a,b", "@x", "`(1)", "user’s list", "‘x’", "a‚b‛c"]
    command = archive_terminal_command(home, str(listing), threads_, powershell=True)
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "function tsw { foreach ($a in $args) { [Console]::Out.WriteLine($a) } }; " + command
    )
    out = (
        subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=slack(120),
            check=True,
        )
        .stdout.lstrip("﻿")  # a UTF-8 BOM PowerShell may write first
        .splitlines()
    )
    assert out == [
        *["review", "threads", "--archive", "--home", str(home.resolve())],
        *["--from", str(listing.resolve())],
        *[w for t in threads_ for w in ("--thread", t)],
    ]
