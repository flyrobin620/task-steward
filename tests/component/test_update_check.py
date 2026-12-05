"""The new-version check and the preview by the target commit on real git (T400, DN030 §3).

``gh`` is the stand-in ``tests/fixtures/fake_gh.py`` (simulated CI conclusions); git, the data
directory, its cache and the user settings are real, in the test's directories.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_terminal_update import FakeGh, Remote, _git, _runs
from tests.machine_harness import Harness
from tsw.config import DEFAULTS
from tsw.home import Home, record_render
from tsw.host import dashboard_service as ds
from tsw.host import release_notes as rn
from tsw.host import update_check as uc
from tsw.host import update_notice as un
from tsw.host import update_plan as up
from tsw.hosts.claude_code.integration import AUTO_MODE_RULES

UC = "UC-HOST-014"
PLAN = "UC-HOST-009"


def _notes(*numbers: int) -> str:
    return json.dumps(
        {
            "notes": [
                {"n": n, "date": "2026-12-05", "kind": "feature", "zh": f"功能 {n}", "en": f"F{n}"}
                for n in numbers
            ]
        }
    )


@pytest.fixture
def env() -> dict[str, str]:
    return dict(os.environ)


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


@pytest.fixture
def gh(tmp_path: Path, env: dict[str, str]) -> FakeGh:
    return FakeGh(tmp_path, env)


def _pull(remote: Remote) -> None:
    _git(remote.checkout, "pull", "-q", "--ff-only")


def _installed(home: Home, remote: Remote) -> None:
    record_render(home, {"commit": remote.head(), "dirty": False, "at": "2026-12-05T00:00:00Z"})


@pytest.mark.use_case(UC)
def test_a_newer_version_whose_ci_passed_brings_its_notes(
    home: Home, remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    remote.push({rn.PATH: _notes(1)}, "notes 1")
    _pull(remote)
    _installed(home, remote)
    target = remote.push({rn.PATH: _notes(1, 2, 3), "tsw/a.py": "a = 1\n"}, "notes 2 and 3")
    gh.set(_runs(target, "success"))
    found = uc.check(home, env, repo=remote.checkout)
    assert found["outcome"] == "available" and found["target"] == target
    assert [n["n"] for n in found["notes"]] == [2, 3]
    assert found["base"] == remote.head() and found["commits"] == 1
    assert found["ci"]["conclusion"] == "success" and found["ci"]["url"]
    # Not on Windows with the service, or switched off: the user asks for the update.
    assert found["how"] == uc.ASK_UPDATE
    # The checkout is not moved: only the remote branch is.
    assert remote.head() != target
    assert any(line.startswith("- [新功能] 功能 3") for line in uc.summary(found, "zh"))


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("runs", "outcome"),
    [
        ({}, "ci_pending"),
        ("in_progress", "ci_pending"),
        ("failure", "ci_failed"),
    ],
)
def test_a_target_without_passing_ci_is_not_available(
    home: Home, remote: Remote, gh: FakeGh, env: dict[str, str], *, runs: Any, outcome: str
) -> None:
    _installed(home, remote)
    target = remote.push({rn.PATH: _notes(1)}, "notes 1")
    if runs == "in_progress":
        gh.set(_runs(target, "", status="in_progress"))
    elif runs == "failure":
        gh.set(_runs(target, "success", "failure"))
    found = uc.check(home, env, repo=remote.checkout)
    assert found["outcome"] == outcome and "how" not in found
    assert [n["n"] for n in found["notes"]] == [1]


@pytest.mark.use_case(UC)
def test_nothing_newer_is_current_and_reads_no_ci(
    home: Home, remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    _installed(home, remote)
    found = uc.check(home, env, repo=remote.checkout)
    assert found["outcome"] == "current" and found["notes"] == []
    assert not [c for c in gh.calls() if c["args"][:2] == ["run", "list"]]


@pytest.mark.use_case(UC)
def test_the_installed_version_is_the_oldest_running_one(
    home: Home, remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    old = remote.head()
    remote.push({rn.PATH: _notes(1)}, "notes 1")
    _pull(remote)
    _installed(home, remote)  # rendered the newer one, the main session still runs ``old``
    gh.set(_runs(remote.head(), "success"))
    # The main session has not loaded note 1 yet: it is still to tell.
    found = uc.check(home, env, running=[old], repo=remote.checkout)
    assert found["base"] == old and found["outcome"] == "available"
    assert [n["n"] for n in found["notes"]] == [1]
    # Once it runs what was rendered, nothing is newer.
    found = uc.check(home, env, running=[remote.head()], repo=remote.checkout)
    assert found["base"] == remote.head() and found["outcome"] == "current"


@pytest.mark.use_case(UC)
def test_a_failed_fetch_is_an_error(home: Home, remote: Remote, env: dict[str, str]) -> None:
    _installed(home, remote)
    # The checkout's origin points nowhere.
    _git(remote.checkout, "config", "--unset-all", f"url.{remote.bare.as_posix()}.insteadOf")
    _git(remote.checkout, "config", "remote.origin.url", str(remote.bare.parent / "nowhere.git"))
    found = uc.check(home, env, repo=remote.checkout)
    assert found["outcome"] == "error" and "fetch" in found["error"]


# ---------------------------------------------------------------------- the preview (F-T391-1)


def _plan(home: Home, repo: Path, **kwargs: Any) -> dict[str, Any]:
    with Harness(home).ledger.view() as conn:
        return up.build(home, env=os.environ, config=DEFAULTS, conn=conn, repo=repo, **kwargs)


def _rules_source(rules: Sequence[str]) -> str:
    names = [f"R{i}" for i in range(len(rules))]
    lines = [f"{name} = {json.dumps(rule)}" for name, rule in zip(names, rules, strict=True)]
    return "\n".join([*lines, f"AUTO_MODE_RULES = ({', '.join(names)},)", ""])


@pytest.mark.use_case(PLAN)
def test_a_preview_judges_the_projection_and_the_rules_by_the_target(
    home: Home, remote: Remote
) -> None:
    current = list(AUTO_MODE_RULES)
    remote.push(
        {
            "tsw/projection.py": "REDUCER_VERSION = 5\n",
            up.CLAUDE_CODE_RULES: _rules_source(current),
        },
        "base",
    )
    _pull(remote)
    _installed(home, remote)
    settings = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    settings.write_text(json.dumps({"autoMode": {"allow": current}}), encoding="utf-8")
    changed = [current[0].split(":", 1)[0] + ": a new text", *current[1:]]
    target = remote.push(
        {
            "tsw/projection.py": "REDUCER_VERSION = 6\n",
            up.CLAUDE_CODE_RULES: _rules_source(changed),
            rn.PATH: _notes(1),
        },
        "projection and rules",
    )
    _git(remote.checkout, "fetch", "-q", "origin")
    plan = _plan(home, remote.checkout, to=target)
    assert plan["state"]["preview"] is True and plan["state"]["host_rules_source"] == "target"
    assert {"ledger_rebuild", "host_rules"} <= set(plan["pending"])
    assert [r["state"] for r in plan["state"]["host_rules"]] == ["outdated"]
    assert plan["terminal"]["recommended"] is True
    assert [n["n"] for n in plan["release_notes"]] == [1]
    # Without the target's rules the running code's are compared, and the plan says so.
    unreadable = remote.push({up.CLAUDE_CODE_RULES: "AUTO_MODE_RULES = rules()\n"}, "unreadable")
    _git(remote.checkout, "fetch", "-q", "origin")
    plan = _plan(home, remote.checkout, to=unreadable)
    assert plan["state"]["host_rules_source"] == "running"
    assert "host_rules" not in plan["pending"]
    # Fast-forwarded: the target is HEAD, judged by the current state (readable projection).
    _pull(remote)
    plan = _plan(home, remote.checkout)
    assert plan["state"]["preview"] is False
    assert "ledger_rebuild" not in plan["pending"]


@pytest.mark.use_case(UC)
def test_closing_the_app_finishes_the_update_where_the_service_is_installed(
    home: Home, env: dict[str, str]
) -> None:
    """Review r1 F3: ``how`` with the Dashboard service registered in the Task Scheduler
    stand-in (``tests/fixtures/fake_schtasks.py``)."""
    assert uc.how(home, env) == uc.ASK_UPDATE
    # A task with an older definition: the watcher would skip the update (PR #137).
    state = Path(env[ds.STATE_ENV]) / "fake-schtasks.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    name = ds.task_name(ds.home_key(home))
    state.write_text(json.dumps({"tasks": {name: {"xml": "<Task/>"}}, "calls": []}), "utf-8")
    assert uc.how(home, env) == uc.ASK_UPDATE
    assert ds._register(home, env, ds.home_key(home))[0] == 0
    assert uc.how(home, env) == (uc.RESTART_APP if os.name == "nt" else uc.ASK_UPDATE)
    config = home.root / "config" / "task-steward.json"
    config.write_text(
        json.dumps({"version": 1, "update": {"auto_on_app_close": False}}), encoding="utf-8"
    )
    assert uc.how(home, env) == uc.ASK_UPDATE


@pytest.mark.use_case(UC)
def test_the_running_versions_notes_are_not_told_again(home: Home, remote: Remote) -> None:
    """Review r1 F1: the notes the running version has, read from its commit in real git."""
    first = remote.push({rn.PATH: _notes(1, 2)}, "notes 1 and 2")
    _pull(remote)
    assert un.installed_notes(first, remote.checkout) == 2
    assert un.installed_notes(None, remote.checkout) == 0
    un.save(
        home,
        {
            "outcome": "available",
            "target": first,
            "target_date": "2026-12-05",
            "notes": [{"n": 2, "date": "2026-12-05", "kind": "fix", "zh": "二", "en": "two"}],
            "how": "ask_update",
        },
    )
    assert un.take(home, "zh-CN", first, remote.checkout) is None
    assert "told_n" not in un.load(home)
    told = un.take(home, "zh-CN", remote.first, remote.checkout)
    assert told is not None and [n["n"] for n in told["notes"]] == [2]
