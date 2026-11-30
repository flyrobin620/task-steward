"""Archiving and listing review threads against a stand-in ``codex app-server`` (DN004 §3.5).

The stand-in keeps threads across processes the way codex-cli 0.163.0 did in the T372 probes
(CX004 §6): archiving a thread with no unarchived record fails with ``no rollout found``, an
archived thread cannot be resumed until it is unarchived, and ``thread/list`` comes in pages.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support import REPO_ROOT
from tsw.review import codex

pytestmark = pytest.mark.use_case("UC-REVIEW-005")

FAKE = REPO_ROOT / "tests" / "fixtures" / "fake_codex_app_server.py"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    wrapper = tmp_path / "codex.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    monkeypatch.setenv("FAKE_CODEX_ANSWERS", str(tmp_path / "answers.json"))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(tmp_path / "codex.log"))
    threads = tmp_path / "threads.json"
    monkeypatch.setenv("FAKE_CODEX_THREADS", str(threads))
    (tmp_path / "answers.json").write_text("[]", encoding="utf-8")
    return threads


def wrapper(store: Path) -> str:
    return str(store.parent / "codex.cmd")


def seed(store: Path, **threads: dict[str, Any]) -> None:
    store.write_text(
        json.dumps(
            {
                k: {"originator": "tsw-review", "cwd": "c", "createdAt": 1, "updatedAt": 1}
                | {"archived": False}
                | v
                for k, v in threads.items()
            }
        ),
        encoding="utf-8",
    )


def archived(store: Path) -> dict[str, bool]:
    return {k: v["archived"] for k, v in json.loads(store.read_text(encoding="utf-8")).items()}


def test_threads_are_archived_on_one_server_and_each_gets_a_status(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(store, a={}, b={"archived": True}, c={})
    monkeypatch.setenv("FAKE_CODEX_FAIL_ARCHIVE", "c")
    out = codex.archive_threads(["a", "b", "missing", "c"], executable=wrapper(store))
    assert out["a"] == ("archived", None)
    # Already archived and never stored look alike to Codex: neither is left unarchived.
    assert out["b"][0] == "not_found" and "no rollout found" in str(out["b"][1])
    assert out["missing"][0] == "not_found"
    assert out["c"][0] == "failed" and "archive refused" in str(out["c"][1])
    assert archived(store) == {"a": True, "b": True, "c": False}
    log = (store.parent / "codex.log").read_text(encoding="utf-8").splitlines()
    assert sum('"initialize"' in line for line in log) == 1


def test_a_missing_command_line_fails_every_thread(tmp_path: Path) -> None:
    out = codex.archive_threads(["a", "b"], executable=str(tmp_path / "nope.exe"))
    assert {k: v[0] for k, v in out.items()} == {"a": "failed", "b": "failed"}
    assert codex.archive_threads([], executable=str(tmp_path / "nope.exe")) == {}


def test_listing_follows_every_page_and_keeps_the_originator(store: Path) -> None:
    seed(
        store,
        **{f"t{i}": {"originator": "tsw-review" if i % 2 else "Codex Desktop"} for i in range(5)},
    )
    seed_archived = json.loads(store.read_text(encoding="utf-8"))
    seed_archived["t4"]["archived"] = True
    store.write_text(json.dumps(seed_archived), encoding="utf-8")
    listed = codex.list_threads(archived=False, executable=wrapper(store))
    assert sorted(t["id"] for t in listed) == ["t0", "t1", "t2", "t3"]  # two pages and a half
    assert {t["id"]: t["originator"] for t in listed}["t1"] == "tsw-review"
    assert [t["id"] for t in codex.list_threads(archived=True, executable=wrapper(store))] == ["t4"]
    sent = [
        json.loads(line)
        for line in (store.parent / "codex.log").read_text(encoding="utf-8").splitlines()
    ]
    listing = [m["params"] for m in sent if m.get("method") == "thread/list"]
    assert all("vscode" in p["sourceKinds"] for p in listing)  # review threads are vscode


def test_review_connections_name_the_originator_and_an_archived_thread_resumes(
    store: Path, tmp_path: Path
) -> None:
    first = codex.run_review(
        "p", cwd=tmp_path, model="m", effort="low", timeout_seconds=30, executable=wrapper(store)
    )
    thread = str(first.thread_id)
    assert json.loads(store.read_text(encoding="utf-8"))[thread]["originator"] == codex.ORIGINATOR
    assert codex.archive_threads([thread], executable=wrapper(store))[thread][0] == "archived"
    # The sweep may archive a thread a later round of the same cycle continues: unarchived first.
    again = codex.run_review(
        "p",
        cwd=tmp_path,
        model="m",
        effort="low",
        timeout_seconds=30,
        executable=wrapper(store),
        resume_thread=thread,
    )
    assert (again.thread_id, again.status) == (thread, "completed")
    assert archived(store)[thread] is False


def test_a_server_gone_mid_batch_keeps_what_was_archived(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(store, a={}, b={}, c={})
    monkeypatch.setenv("FAKE_CODEX_EXIT_ON_ARCHIVE", "b")
    out = codex.archive_threads(["a", "b", "c"], executable=wrapper(store))
    assert out["a"] == ("archived", None)
    assert out["b"][0] == "failed" and out["c"][0] == "failed"
    assert archived(store) == {"a": True, "b": False, "c": False}
