"""Self-review of a task with extra repositories (DN004 §3.6, T387): one round reviews the
primary repository and every extra repository with a worktree, each over its own range; rounds
record a HEAD per repository; submit checks an extra repository's merged head against it."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_extra_repos import CI, DECK_MERGE
from tests.component.test_review_run import HIGH, FakeReviewer
from tests.component.test_workspace import checkout, git
from tests.machine_harness import Harness
from tsw.cli import terminal_quote
from tsw.errors import TswError
from tsw.home import Home
from tsw.host.identity import SESSION_ENV
from tsw.machine.base import Caller
from tsw.review import run as review_run

pytestmark = pytest.mark.use_case("UC-MULTIREPO-002")

WORKER = Caller("worker", "w-1", "m1")
MERGE = {"push": True, "create_pr": True, "merge": True}


def harness(home: Home, demo: Path, deck: Path, *, session: str = "codex-app-server") -> Harness:
    repositories: dict[str, Any] = {
        "demo": {"path": str(demo), "repository": "example/demo", "delivery": MERGE},
        "deck": {
            "path": str(deck),
            "aliases": ["wd"],
            "repository": "example/deck",
            "delivery": MERGE,
        },
        # Registered, but with no checkout on this machine: no worktree is made for it.
        "misc": {"path": str(home.root / "nowhere"), "repository": "example/misc"},
    }
    return Harness(
        home,
        {
            "repositories": repositories,
            # Any existing program will do: the reviewer itself is injected.
            "roles": {
                "reviewer": {
                    "session": session,
                    "executable": sys.executable,
                    **({"model": "claude-sonnet-5-5"} if session == "claude-headless" else {}),
                }
            },
        },
    )


def started(
    tmp_path: Path, home: Home, *, session: str = "codex-app-server"
) -> tuple[Harness, Path]:
    """A live worker of T001 (primary demo, extra deck and misc); returns the execution dir."""
    other = tmp_path / "other"
    other.mkdir()
    h = harness(home, checkout(tmp_path), checkout(other), session=session)
    h.register("T001", extra_repos=["deck", "misc"])
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    data = out["events"][0]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=data["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    return h, home.root / "work" / "T001" / "a1"


def commit(worktree: Path, name: str, text: str = "x\n") -> str:
    (worktree / name).write_text(text, encoding="utf-8")
    git(worktree, "add", name)
    git(worktree, "commit", "-q", "-m", f"add {name}")
    return git(worktree, "rev-parse", "HEAD")


def answer(head: str, *findings: dict[str, Any], deck: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "verdict": "changes_requested" if findings else "pass",
        "summary": "s",
        "reviewed_head": head,
        "findings": list(findings),
    }
    if deck is not None:
        out["reviewed_repos"] = {"deck": deck}
    return out


def review(h: Harness, root: Path, **options: Any) -> dict[str, Any]:
    return review_run.run_round(
        h.home, {SESSION_ENV: "w-1"}, root / "demo", machine="m1", **options
    )


def started_events(h: Harness) -> list[dict[str, Any]]:
    return [dict(e.data) for e in h.ledger.storage.read() if e.type == "review.started"]


def test_a_round_reviews_every_repository_over_its_own_range(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, root = started(tmp_path, home)
    demo_base, deck_base = (git(root / r, "rev-parse", "HEAD") for r in ("demo", "deck"))
    demo_head = commit(root / "demo", "a.txt")
    deck_head = commit(root / "deck", "b.txt")
    fake = FakeReviewer(answer(demo_head, deck=deck_head[:8]))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    out = review(h, root)
    assert out["verdict"] == "pass" and out["reviewed_repos"] == {"deck": deck_head}
    (data,) = started_events(h)
    assert data["repos"] == {"deck": {"head": deck_head, "base": deck_base}}
    assert data["repos_skipped"] == {"misc": "no_worktree"}
    completed = [e.data for e in h.ledger.storage.read() if e.type == "review.completed"]
    assert completed[0]["reviewed_repos"] == {"deck": deck_head}  # the abbreviation resolved
    prompt = fake.calls[0]["prompt"]
    assert f"git diff {demo_base}..{demo_head}" in prompt
    deck_path = str(root / "deck").replace(chr(92), "/")
    quoted = terminal_quote(deck_path, powershell=os.name == "nt")
    assert f"git -C {quoted} diff {deck_base}..{deck_head}" in prompt
    assert "附加仓库 misc：本轮不评审（执行目录中没有它的 worktree）" in prompt
    assert f'"reviewed_repos":{{"deck":"{deck_head}"}}' in prompt
    assert fake.calls[0]["cwd"] == root / "demo"  # the reviewer still starts in the primary
    meta = json.loads((home.root / "runs/T001/a1/review/r1-run.json").read_text(encoding="utf-8"))
    assert meta["repos"]["deck"]["head"] == deck_head
    assert meta["repos_skipped"] == {"misc": "no_worktree"}
    projected = h.query("SELECT repos FROM review_rounds WHERE task_id = 'T001'")
    assert json.loads(projected[0]["repos"])["deck"]["head"] == deck_head


def test_a_reviewer_must_echo_each_repository_and_a_retry_keeps_the_recorded_range(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, root = started(tmp_path, home)
    demo_head = commit(root / "demo", "a.txt")
    deck_head = commit(root / "deck", "b.txt")
    fake = FakeReviewer(
        answer(demo_head),  # no reviewed_repos
        answer(demo_head, deck=demo_head),  # another commit
        answer(demo_head, deck=deck_head),
    )
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    first = review(h, root)
    assert first["outcome"] == "review.failed" and "deck" in first["error"]
    second = review(h, root)
    assert second["outcome"] == "review.failed" and deck_head in second["error"]
    commit(root / "deck", "c.txt")  # the worktree moves on: the retry keeps the recorded range
    with pytest.raises(TswError) as moved:
        review(h, root, repos={"wd": {"head": "HEAD"}})
    assert moved.value.details["reason"] == "retry_scope_mismatch"
    out = review(h, root)
    assert (out["round"], out["reviewed_repos"]) == (1, {"deck": deck_head})
    assert f"diff {git(root / 'deck', 'rev-parse', 'HEAD~1')}" not in fake.calls[2]["prompt"]
    assert f"..{deck_head}`" in fake.calls[2]["prompt"]


def test_named_ranges_are_checked_before_the_round_opens(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, root = started(tmp_path, home)
    commit(root / "demo", "a.txt")
    deck_base = git(root / "deck", "rev-parse", "HEAD")
    deck_head = commit(root / "deck", "b.txt")
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer())
    for repos, reason in (
        ({"elsewhere": {"head": "HEAD"}}, "invalid_input"),
        ({"misc": {"head": "HEAD"}}, "no_worktree"),
        ({"wd": {"base": "--output=x"}}, "invalid_base"),
        ({"deck": {"head": "no-such-ref"}}, "invalid_head"),
    ):
        with pytest.raises(TswError) as refused:
            review(h, root, repos=repos)
        assert refused.value.details["reason"] == reason
    assert not started_events(h)
    fake = FakeReviewer(answer(git(root / "demo", "rev-parse", "HEAD"), deck=deck_base))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    # A named base equal to the head leaves nothing of the task's to review there.
    review(h, root, repos={"deck": {"base": deck_head}})
    (data,) = started_events(h)
    assert data["repos"] == {} and data["repos_skipped"]["deck"] == "no_changes"
    assert "reviewed_repos" not in fake.calls[0]["prompt"]


def test_increments_are_per_repository_and_a_merged_repository_keeps_its_base(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, root = started(tmp_path, home)
    demo_head = commit(root / "demo", "a.txt")
    deck_base = git(root / "deck", "rev-parse", "HEAD")
    deck_head = commit(root / "deck", "b.txt")
    fake = FakeReviewer(answer(demo_head, HIGH, deck=deck_head), answer("", deck=deck_head))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    review(h, root)
    h.run(
        "review_triage", WORKER, task_id="T001", round=1, items=[{"finding": "F1", "action": "fix"}]
    )
    h.run("review_decide", WORKER, task_id="T001", round=1, decision="iterate", head=demo_head)
    fixed = commit(root / "demo", "fix.txt")
    # deck is merged meanwhile: its main now is the task's HEAD, so the fork point is the HEAD.
    git(root / "deck", "push", "-q", "origin", "HEAD:main")
    git(root / "deck", "fetch", "-q", "origin")
    fake.answers[0]["reviewed_head"] = fixed
    review(h, root)
    second = started_events(h)[1]
    assert second["repos"] == {"deck": {"head": deck_head, "base": deck_base}}
    prompt = fake.calls[1]["prompt"]
    assert fake.calls[1]["resume_thread"] == "thread-1"
    assert f"`git diff {demo_head}..{fixed}`" in prompt
    assert f"上一轮评审的 HEAD 也是 {deck_head}：上一轮以来没有改动" in prompt


def test_a_reviewer_without_a_shell_gets_a_diff_file_per_repository(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, root = started(tmp_path, home, session="claude-headless")
    demo_head = commit(root / "demo", "a.txt")
    deck_head = commit(root / "deck", "b.txt", "deck change\n")
    fake = FakeReviewer(answer(demo_head, deck=deck_head))
    monkeypatch.setitem(review_run.REVIEWERS, "claude-headless", fake)
    review(h, root)
    folder = home.root / "runs" / "T001" / "a1" / "review"
    # Each extra repository's diffs in a folder of its own: no repository ID (``since`` for
    # one) can make them collide with the primary's or another repository's (PR review F1).
    patch = folder / "r1-repos" / "deck" / "diff.patch"
    assert "deck change" in patch.read_text(encoding="utf-8")
    assert (folder / "r1-diff.patch").is_file()
    request = (folder / "r1-request.md").read_text(encoding="utf-8")
    assert str(patch) in request
    assert root / "deck" in fake.calls[0]["add_dirs"]


def test_a_task_without_extra_repositories_records_nothing_new(home: Home) -> None:
    h = Harness(home)
    h.register("T001")
    h.plan("T001")
    worker = h.dispatch("T001")
    with pytest.raises(TswError) as refused:
        h.run(
            "review_start",
            worker,
            task_id="T001",
            head="h1",
            reviewer={"session": "codex-app-server", "model": "gpt-6-astra"},
            repos={"deck": {"head": "d1"}},
        )
    assert refused.value.details["reason"] == "invalid_input"
    h.review_round(worker, "T001", "h1")
    (data,) = started_events(h)
    assert "repos" not in data and "repos_skipped" not in data


@pytest.mark.transition("G-SUBMIT")
def test_submit_requires_each_merged_head_to_be_the_last_reviewed_one(home: Home) -> None:
    h = Harness(
        home,
        {
            "repositories": {
                "demo": {"path": "~/src/demo", "repository": "example/demo", "delivery": MERGE},
                "deck": {"path": "~/src/deck", "repository": "example/deck", "delivery": MERGE},
            }
        },
    )
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    w = h.dispatch("T001")
    # A round records a complete range for every extra repository (PR #115 review).
    with pytest.raises(TswError) as no_base:
        h.run(
            "review_start",
            w,
            task_id="T001",
            head="h1",
            reviewer={"session": "codex-app-server", "model": "gpt-6-astra"},
            repos={"deck": {"head": "d1"}},
        )
    assert no_base.value.details["reason"] == "invalid_input"
    # review_complete holds the reviewer to the recorded HEAD of each repository.
    round_no = int(
        h.run(
            "review_start",
            w,
            task_id="T001",
            head="h1",
            reviewer={"session": "codex-app-server", "model": "gpt-6-astra"},
            repos={"deck": {"head": "d1", "base": "d0"}},
        )["events"][0]["data"]["round"]
    )
    with pytest.raises(TswError) as wrong:
        h.run(
            "review_complete",
            w,
            task_id="T001",
            round=round_no,
            result_path="runs/T001/review/r1.json",
            result=answer("h1", deck="d9"),
        )
    assert wrong.value.details["field"] == "reviewed_repos"
    h.run(
        "review_complete",
        w,
        task_id="T001",
        round=round_no,
        result_path="runs/T001/review/r1.json",
        result=answer("h1", deck="d1"),
    )
    h.run("review_triage", w, task_id="T001", round=round_no, items=[])
    h.run("review_decide", w, task_id="T001", round=round_no, decision="finalize", head="h1")
    draft = home.root / "work" / "T001" / "a1"
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "result.md").write_text("# 报告", encoding="utf-8")
    (draft / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    base: dict[str, Any] = {
        "task_id": "T001",
        "head": "h1",
        "report_md": "work/T001/a1/result.md",
        "report_html": "work/T001/a1/result.html",
        "worktree_clean": True,
        "merge_skipped": "主仓库没有改动",
    }
    with pytest.raises(TswError) as unreviewed:
        h.run("submit", w, **base, extra_merges=[{**DECK_MERGE, "merged_head": "d2"}])
    details = unreviewed.value.details
    assert (details["check"], details["reviewed_head"]) == ("extra_merged_head", "d1")
    out = h.run("submit", w, **base, extra_merges=[{**DECK_MERGE, "ci": CI}])
    assert out["events"][0]["data"]["submission"]["extra_merges"][0]["merged_head"] == "d1"


@pytest.mark.transition("G-SUBMIT")
def test_submit_refuses_a_merge_in_a_repository_the_last_round_did_not_review(
    home: Home,
) -> None:
    h = Harness(
        home,
        {
            "repositories": {
                "demo": {"path": "~/src/demo", "repository": "example/demo", "delivery": MERGE},
                "deck": {"path": "~/src/deck", "repository": "example/deck", "delivery": MERGE},
            }
        },
    )
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    w = h.dispatch("T001")
    h.finalize(w, "T001", head="h1")  # the round reviewed no extra repository
    attempt = h.task("T001")["current_attempt"]
    draft = home.root / "work" / "T001" / attempt
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "result.md").write_text("# 报告", encoding="utf-8")
    (draft / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    with pytest.raises(TswError) as refused:
        h.run(
            "submit",
            w,
            task_id="T001",
            head="h1",
            report_md=f"work/T001/{attempt}/result.md",
            report_html=f"work/T001/{attempt}/result.html",
            worktree_clean=True,
            merge_skipped="主仓库没有改动",
            extra_merges=[DECK_MERGE],
        )
    assert refused.value.details["check"] == "extra_merged_head"
    assert "没有覆盖" in str(refused.value)


def test_an_unknown_fork_point_is_not_taken_for_no_changes(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """History with no common ancestor leaves the range unknown: the round is refused before it
    opens instead of skipping the repository as unchanged (PR review F2)."""
    h, root = started(tmp_path, home)
    commit(root / "demo", "a.txt")
    git(root / "deck", "checkout", "-q", "--orphan", "unrelated")
    commit(root / "deck", "b.txt")
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", FakeReviewer())
    with pytest.raises(TswError) as refused:
        review(h, root)
    assert (refused.value.details["reason"], refused.value.details["repo"]) == (
        "base_missing",
        "deck",
    )
    assert not started_events(h)


def test_the_default_base_follows_the_repositorys_own_remote(
    tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An extra repository with ``remote: upstream`` is compared with ``upstream/*``, as its
    worktree was made, not with ``origin/*`` (PR #115 review)."""
    h, root = started(tmp_path, home)
    deck = root / "deck"
    git(deck, "remote", "rename", "origin", "upstream")
    config = json.loads(home.path("config/task-steward.json").read_text(encoding="utf-8"))
    config["repositories"]["deck"]["remote"] = "upstream"
    home.path("config/task-steward.json").write_text(json.dumps(config), encoding="utf-8")
    demo_head = commit(root / "demo", "a.txt")
    commit(deck, "b.txt")
    # Merged upstream: upstream/main is the task's HEAD, while the local main is still behind.
    git(deck, "push", "-q", "upstream", "HEAD:main")
    git(deck, "fetch", "-q", "upstream")
    fake = FakeReviewer(answer(demo_head))
    monkeypatch.setitem(review_run.REVIEWERS, "codex-app-server", fake)
    review(h, root)
    (data,) = started_events(h)
    assert data["repos_skipped"]["deck"] == "no_changes"


@pytest.mark.parametrize(
    ("nt", "expected"),
    [
        (True, "`git -C 'C:/data dir/O''Brien/deck' diff b0..h1`"),
        (False, "`git -C 'C:/data dir/O'\"'\"'Brien/deck' diff b0..h1`"),
    ],
)
def test_a_worktree_path_is_quoted_for_the_reviewers_shell(
    monkeypatch: pytest.MonkeyPatch, nt: bool, expected: str
) -> None:
    """Spaces and quotes in the path survive the reviewer's shell: PowerShell on Windows, where
    Codex runs its commands, a POSIX shell elsewhere (PR #115 review, round 4)."""
    path = Path("C:/data dir/O'Brien/deck")  # made before os.name is changed
    monkeypatch.setattr(review_run.os, "name", "nt" if nt else "posix")
    assert review_run._diff_ref("b0", "h1", None, path) == expected  # pyright: ignore[reportPrivateUsage]
