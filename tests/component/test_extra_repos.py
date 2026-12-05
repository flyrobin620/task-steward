"""A task that registers extra repositories: each gets a worktree and its own delivery
authorization; the hook lets the worker push, open PRs and merge per repository; the submission
records the merges in them (DN039 §1, T381)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.component.test_workspace import checkout, git
from tests.machine_harness import Harness
from tsw.errors import TswError
from tsw.home import Home, workdir_path
from tsw.hosts.claude_code.hooks import Guard
from tsw.machine.base import Caller

pytestmark = pytest.mark.use_case("UC-MULTIREPO-001")
CI = {"commit": "m2", "conclusion": "success", "url": "https://example.com/actions/runs/8"}
DECK_MERGE = {
    "repo": "deck",
    "pr": "https://github.com/example/deck/pull/4",
    "merge_commit": "m2",
    "merged_head": "d1",
    "ci": CI,
    "live": "不需要：只改文档",
}


def deck_checkout(tmp_path: Path) -> Path:
    """A second checkout, beside the first, with its own bare origin."""
    other = tmp_path / "other"
    other.mkdir()
    return checkout(other)


def harness(
    home: Home,
    demo: Path | None = None,
    deck: Path | None = None,
    *,
    deck_delivery: dict[str, bool] | None = None,
) -> Harness:
    repositories: dict[str, Any] = {
        "demo": {
            "path": str(demo) if demo else "~/src/demo",
            "repository": "example/demo",
            "delivery": {"push": True, "create_pr": True, "merge": True},
        },
        "deck": {
            "path": str(deck) if deck else "~/src/deck",
            "aliases": ["wd"],
            "repository": "example/deck",
            "delivery": deck_delivery or {"push": True, "create_pr": True, "merge": True},
        },
        "misc": {"path": "~/src/misc", "repository": "example/misc"},
    }
    return Harness(home, {"repositories": repositories})


def reason_of(call: Any) -> tuple[str, Any]:
    with pytest.raises(TswError) as exc:
        call()
    return str(exc.value.details.get("reason")), exc.value.details


@pytest.mark.transition("T01")
@pytest.mark.transition("G-PLAN")
def test_registration_records_the_extra_repositories_by_id(home: Home) -> None:
    h = harness(home)
    for given, problem in (
        (["nowhere"], "附加仓库未在配置中登记"),
        (["demo"], "不能是任务的主仓库"),
        (["deck", "wd"], "重复"),
    ):
        with pytest.raises(TswError) as exc:
            h.register("T001", extra_repos=given)
        assert problem in str(exc.value)
    out = h.run(
        "task_register",
        task_id="T001",
        title="跨仓库",
        repo="demo",
        kind="code",
        goal="改两个仓库",
        acceptance=["完成"],
        extra_repos=["wd"],
    )
    assert out["events"][0]["data"]["extra_repos"] == ["deck"]
    assert h.task("T001")["extra_repos"] == '["deck"]'
    card = home.path("todo/T001.md").read_text(encoding="utf-8")
    assert "- 附加仓库：deck" in card
    h.register("T002")  # without extra repositories nothing changes
    assert h.task("T002")["extra_repos"] == "[]"
    h.plan("T001")
    assert h.status("T001") == "ready"


def test_dispatch_makes_a_worktree_for_every_repository_and_the_brief_lists_them(
    home: Home, tmp_path: Path
) -> None:
    demo, deck = checkout(tmp_path), deck_checkout(tmp_path)
    h = harness(home, demo, deck, deck_delivery={"push": True, "create_pr": True})
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    data = started["events"][0]["data"]
    root = home.root / "work" / "T001" / "a1"
    assert data["worktree"]["path"] == str(root / "demo")
    (extra,) = data["extra_worktrees"]
    assert extra["repo"] == "deck" and extra["path"] == str(root / "deck")
    assert extra["branch"] == data["worktree"]["branch"] == "tsw/t001-a1"
    assert git(root / "deck", "rev-parse", "--abbrev-ref", "HEAD") == "tsw/t001-a1"
    assert git(root / "deck", "rev-parse", "--show-toplevel").lower().endswith("/deck")
    brief = home.path("runs/T001/a1/brief.md").read_text(encoding="utf-8")
    assert "- 仓库：demo\n- 附加仓库：deck\n" in brief
    assert "- 交付（主仓库 demo）：推送 是；开 PR 是；合并：worker 在门禁" in brief
    assert "- 交付（附加仓库 deck）：推送 是；开 PR 是；合并：worker 不合并" in brief
    section = brief[brief.index("### 附加仓库 deck") : brief.index("## 目标")]
    assert str(root / "deck") in section and "`AGENTS.md`" in section
    assert "合并 否" in section and "extra_merges" in section
    assert brief.index("## 仓库与 worktree") < brief.index("### 附加仓库 deck")


def test_a_failed_extra_worktree_refuses_the_start(home: Home, tmp_path: Path) -> None:
    demo, deck = checkout(tmp_path), deck_checkout(tmp_path)
    h = harness(home, demo, deck)
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    blocker = home.root / "work" / "T001" / "a1" / "deck"
    blocker.mkdir(parents=True)
    (blocker / "x.txt").write_text("x", encoding="utf-8")
    reason, _ = reason_of(
        lambda: h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    )
    assert reason == "worktree_conflict"
    assert not h.query("SELECT * FROM attempts WHERE task_id = 'T001' AND generation > 0")


def test_the_orchestrator_adds_a_repository_with_the_users_confirmation(
    home: Home, tmp_path: Path
) -> None:
    demo, deck = checkout(tmp_path), deck_checkout(tmp_path)
    h = harness(home, demo, deck)
    h.register("T001")
    h.plan("T001")
    h.dispatch("T001")
    root = workdir_path(home, "~/wt/T001")
    assert not (root / "deck").exists()
    update: dict[str, Any] = {
        "task_id": "T001",
        "goal": "实现功能",
        "acceptance": ["功能可用", "测试通过"],
        "user_source": h.source("T001", 1, "change", "也改 deck"),
    }
    reason, details = reason_of(lambda: h.run("task_update", **update, extra_repos=["misc", "x"]))
    assert reason == "invalid_input" and details["repo"] == "x"
    out = h.run("task_update", **update, extra_repos=["deck"])
    data = out["events"][0]["data"]
    assert data["extra_repos"] == ["deck"] and data["previous_extra_repos"] == []
    assert data["extra_worktrees"][0]["path"] == str(root / "deck")
    assert git(root / "deck", "rev-parse", "--abbrev-ref", "HEAD") == "tsw/t001-a1"
    brief = home.path("runs/T001/a1/brief.md").read_text(encoding="utf-8")
    assert "- 附加仓库：deck" in brief and "### 附加仓库 deck" in brief
    assert "revision：2" in brief
    # A later change that does not name them keeps them; an empty list takes them away and
    # leaves the worktree where it is.
    kept = h.run("task_update", **{**update, "user_source": h.source("T001", 2, "change")})
    assert "extra_repos" not in kept["events"][0]["data"]
    assert h.task("T001")["extra_repos"] == '["deck"]'
    removed = h.run(
        "task_update", **{**update, "user_source": h.source("T001", 3, "change")}, extra_repos=[]
    )
    assert removed["events"][0]["data"]["previous_extra_repos"] == ["deck"]
    assert h.task("T001")["extra_repos"] == "[]"
    assert (root / "deck").is_dir()
    brief = home.path("runs/T001/a1/brief.md").read_text(encoding="utf-8")
    assert "附加仓库" not in brief


def worker_task(home: Home, **deck: bool) -> tuple[Harness, Caller]:
    h = harness(home, deck_delivery=deck or None)
    h.register("T001", extra_repos=["deck"])
    h.plan("T001")
    return h, h.dispatch("T001")


def bash(h: Harness, worker: Caller, command: str, cwd: str = "~/wt/T001") -> str | None:
    """The real PreToolUse hook for the worker's shell command; the reason when refused."""
    env = {"CLAUDE_CODE_HOST_SESSION_ID": str(worker.session_id)}
    payload = {
        "cwd": str(workdir_path(h.home, cwd)),
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    out = Guard(h.home, env, payload).run("PreToolUse")
    return None if out is None else str(out["hookSpecificOutput"]["permissionDecisionReason"])


@pytest.mark.use_case("UC-MERGE-001")
def test_the_hook_lets_the_worker_merge_in_every_authorized_repository(home: Home) -> None:
    h, w = worker_task(home, push=True, create_pr=True, merge=True)
    assert bash(h, w, "gh pr merge 3 -R github.com/example/demo --squash") is None
    assert bash(h, w, "gh pr merge 4 -R github.com/example/deck --squash") is None
    assert bash(h, w, "gh pr merge https://github.com/example/deck/pull/4 --squash") is None
    refused = bash(h, w, "gh pr merge 5 -R github.com/example/misc --squash")
    assert refused is not None and "example/misc" in refused
    both = bash(
        h, w, "gh pr merge https://github.com/example/demo/pull/3 -R github.com/example/deck"
    )
    assert both is not None and "一个仓库" in both
    bare = bash(h, w, "gh pr merge 4 --squash")
    assert bare is not None and "github.com/example/deck" in bare


@pytest.mark.use_case("UC-MERGE-001")
def test_an_extra_repository_without_the_authorization_is_refused(home: Home) -> None:
    h, w = worker_task(home, push=False, create_pr=False)
    assert bash(h, w, "gh pr merge 3 -R github.com/example/demo --squash") is None
    refused = bash(h, w, "gh pr merge 4 -R github.com/example/deck --squash")
    assert refused is not None and "repositories.deck.delivery.merge" in refused
    # Pushing and opening PRs follow the repository the command works in.
    assert bash(h, w, "git push origin HEAD") is None
    assert bash(h, w, "git push origin HEAD", cwd="~/wt/T001/demo") is None
    pushed = bash(h, w, "git push origin HEAD", cwd="~/wt/T001/deck")
    assert pushed is not None and "repositories.deck.delivery.push" in pushed
    assert bash(h, w, "cd deck && git push") is not None
    assert bash(h, w, "git -C deck push") is not None
    assert bash(h, w, "gh pr create --fill") is None
    assert bash(h, w, "gh pr create --fill", cwd="~/wt/T001/deck") is not None
    named = bash(h, w, "gh pr create -R example/deck --fill")
    assert named is not None and "repositories.deck.delivery.create_pr" in named
    assert (
        bash(h, w, "gh pr create -R github.com/example/demo --fill", cwd="~/wt/T001/deck") is None
    )


@pytest.mark.transition("G-SUBMIT")
def test_the_submission_records_the_merges_in_extra_repositories(home: Home) -> None:
    h, w = worker_task(home, merge=True)
    h.finalize(w, "T001", head="h1", repos={"deck": {"head": "d1", "base": "d0"}})
    attempt = h.task("T001")["current_attempt"]
    draft = home.root / "work" / "T001" / attempt
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "result.md").write_text("# 报告", encoding="utf-8")
    (draft / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    base: dict[str, Any] = {
        "task_id": "T001",
        "head": "h1",
        "report_md": f"work/T001/{attempt}/result.md",
        "report_html": f"work/T001/{attempt}/result.html",
        "worktree_clean": True,
        "merge_skipped": "主仓库没有改动",
    }
    for merges, check in (
        ([{**DECK_MERGE, "repo": "misc"}], "extra_merge_repo"),
        ([DECK_MERGE, DECK_MERGE], "extra_merge_repo"),
        ([{**DECK_MERGE, "ci": {**CI, "conclusion": "failure"}}], "ci_failed"),
        ([{**DECK_MERGE, "ci": {**CI, "commit": "d1"}}], "ci_commit"),
        ([{**DECK_MERGE, "pr": ""}], "merge"),
    ):
        with pytest.raises(TswError) as exc:
            h.run("submit", w, **base, extra_merges=merges)
        assert (exc.value.details.get("reason"), exc.value.details.get("check")) == (
            "g_submit",
            check,
        )
    out = h.run("submit", w, **base, extra_merges=[{**DECK_MERGE, "repo": "wd"}])
    submission = out["events"][0]["data"]["submission"]
    assert submission["extra_merges"] == [DECK_MERGE]
    assert submission["merge_skipped"] == "主仓库没有改动"
    assert h.status("T001") == "verifying"
    # The orchestrator checks the evidence of every merge, an extra repository's included
    # (DN039 §1, G-ACCEPT; T381 r1 F3).
    accept: dict[str, Any] = {
        "task_id": "T001",
        "verified_head": "h1",
        "summary": "验收通过",
        "acceptance": [
            {"item": "功能可用", "status": "done", "evidence": "测试"},
            {"item": "测试通过", "status": "done", "evidence": "CI"},
        ],
    }
    link = {
        "task_id": "T001",
        "type": "pr",
        "role": "current",
        "evidence": ["gh pr view: MERGED"],
        "verified_at": "2026-11-05T00:00:00Z",
    }
    h.run("output_link", **link, output_id="pr-0", ref="https://example.com/pr/0")
    reason, details = reason_of(lambda: h.run("task_accept", **accept))
    assert (reason, details.get("check")) == ("g_accept", "merged_pr")
    h.run("output_link", **link, output_id="pr-deck", ref=DECK_MERGE["pr"])
    reason, details = reason_of(lambda: h.run("task_accept", **accept))
    assert (reason, details.get("check")) == ("g_accept", "post_merge")
    accepted = h.run("task_accept", **accept, post_merge="已打开 deck 的 CI 链接，m2 为绿")
    assert accepted["events"][0]["data"]["post_merge"] == "已打开 deck 的 CI 链接，m2 为绿"
    review = home.path(f"runs/T001/{attempt}/review.md").read_text(encoding="utf-8")
    assert "worker 合并（附加仓库 deck）" in review and CI["url"] in review


@pytest.mark.transition("G-SUBMIT")
def test_an_extra_repository_merge_needs_its_authorization(home: Home) -> None:
    h, w = worker_task(home, push=True)
    h.finalize(w, "T001", head="h1")
    attempt = h.task("T001")["current_attempt"]
    draft = home.root / "work" / "T001" / attempt
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "result.md").write_text("# 报告", encoding="utf-8")
    (draft / "result.html").write_text("<h1>报告</h1>", encoding="utf-8")
    reason, details = reason_of(
        lambda: h.run(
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
    )
    assert (reason, details.get("check")) == ("g_submit", "merge_authorized")


def test_a_worktree_that_cannot_be_made_leaves_the_task_card_as_it_was(
    home: Home, tmp_path: Path
) -> None:
    """The change is refused before the card is rewritten (PR #112 review)."""
    demo, deck = checkout(tmp_path), deck_checkout(tmp_path)
    h = harness(home, demo, deck)
    h.register("T001")
    h.plan("T001")
    h.dispatch("T001")
    card = home.path("todo/T001.md")
    before = card.read_bytes()
    blocker = workdir_path(home, "~/wt/T001") / "deck"
    blocker.mkdir(parents=True)
    (blocker / "x.txt").write_text("x", encoding="utf-8")
    reason, _ = reason_of(
        lambda: h.run(
            "task_update",
            task_id="T001",
            goal="也改 deck",
            acceptance=["完成"],
            user_source=h.source("T001", 1, "change", "也改 deck"),
            extra_repos=["deck"],
        )
    )
    assert reason == "worktree_conflict"
    assert card.read_bytes() == before
    assert h.task("T001")["revision"] == 1 and h.task("T001")["extra_repos"] == "[]"
