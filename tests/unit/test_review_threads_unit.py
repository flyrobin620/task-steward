"""The rules of review-thread archiving that need no reviewer (DN004 §3.5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tsw.errors import TswError
from tsw.home import Home
from tsw.plugins.catalog import SESSIONS
from tsw.review import threads

pytestmark = pytest.mark.use_case("UC-REVIEW-005")


def test_only_reviewers_with_an_archive_declare_it() -> None:
    archiving = {name for name, caps in SESSIONS.items() if caps.oneshot_archive}
    assert archiving == {"codex-app-server"} == set(threads.ARCHIVERS)
    assert set(threads.LISTERS) <= archiving


def test_a_threads_folder_names_its_task_and_attempt(home: Home, tmp_path: Path) -> None:
    work = home.root / "work"
    assert threads._from_cwd(home, str(work / "T012" / "a2" / "repo")) == ("T012", "a2")  # pyright: ignore[reportPrivateUsage]
    assert threads._from_cwd(home, "\\\\?\\" + str(work / "T012" / "a2")) == ("T012", "a2")  # pyright: ignore[reportPrivateUsage]
    assert threads._from_cwd(home, str(work / "T012")) is None  # pyright: ignore[reportPrivateUsage]
    assert threads._from_cwd(home, str(tmp_path / "work" / "T012" / "a2")) is None  # pyright: ignore[reportPrivateUsage]
    assert threads._from_cwd(home, "") is None  # pyright: ignore[reportPrivateUsage]


def test_the_summary_counts_statuses_and_points_at_the_sweep_on_failure() -> None:
    ok = threads.summarize("T1", "a1", {"x": {"status": "archived"}, "y": {"status": "none"}})
    assert ok["counts"] == {"archived": 1, "none": 1} and "failed" not in ok
    bad = threads.summarize("T1", "a1", {"x": {"status": "failed", "error": "e"}})
    assert bad["failed"] == [{"thread_id": "x", "error": "e"}]
    assert "tsw review threads" in bad["next"]


def test_only_a_recorded_submission_archives(home: Home) -> None:
    assert threads.after_tool(home, "review_decide", {"events": [{"type": "x"}]}) is None
    assert threads.after_tool(home, "submit", {"events": []}) is None
    rejected_like = {"events": [{"type": "worker.note", "task_id": "T1"}]}
    assert threads.after_tool(home, "submit", rejected_like) is None


def test_a_saved_listing_gives_the_threads_it_did_not_skip() -> None:
    listing = {"threads": [{"thread_id": "a", "skip": None}, {"thread_id": "b", "skip": "x"}]}
    assert threads.confirmed_from_listing(json.dumps(listing)) == ["a"]
    assert threads.confirmed_from_listing("[]") == []
    with pytest.raises(TswError):
        threads.confirmed_from_listing("not json")
