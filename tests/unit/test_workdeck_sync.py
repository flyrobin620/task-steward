"""Finding this data directory's workdeck entry and planning to bring it up to date after an
update (DN006 §9.8.2 T2–T5, T382): pure logic."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tsw.config import DEFAULTS
from tsw.host import update_plan as up
from tsw.host import workdeck, workdeck_sync

pytestmark = pytest.mark.use_case("UC-HOST-011")


def _entry(home: Path, plugin_id: str = "tsw") -> dict[str, Any]:
    value = workdeck.manifest(
        home, python=sys.executable, checkout=workdeck_sync.REPO_ROOT, plugin_id=plugin_id
    )
    return {k: v for k, v in value.items() if k != "workdeckPlugin"}


def test_an_entry_is_ours_by_the_data_directory_it_starts_whatever_its_id(tmp_path: Path) -> None:
    home = tmp_path / "tsw-home"
    assert workdeck_sync.ours(_entry(home), home)
    assert workdeck_sync.ours(_entry(home, "tsw-work"), home)
    # The same folder written another way (case, separators) on Windows.
    spelled = _entry(home)
    args = spelled["spawn"]["args"]
    args[args.index("--home") + 1] = (
        str(home.resolve()).upper() if sys.platform == "win32" else (str(home.resolve()))
    )
    assert workdeck_sync.ours(spelled, home)
    assert not workdeck_sync.ours(_entry(tmp_path / "other-home"), home)
    assert not workdeck_sync.ours({"id": "x", "url": "http://127.0.0.1:1/"}, home)
    other_app = _entry(home)
    other_app["spawn"]["args"] = ["-m", "taskboard", "serve", "--home", str(home)]
    assert not workdeck_sync.ours(other_app, home)


def test_an_entry_is_current_only_when_it_is_the_manifest_made_now(tmp_path: Path) -> None:
    home = tmp_path / "tsw-home"
    entry = _entry(home)
    assert workdeck_sync.current(entry, workdeck_sync.wanted(entry, home))
    # An entry from before T368 / T378: no files, no senders.
    old = {k: v for k, v in entry.items() if k not in ("files", "senders")}
    assert not workdeck_sync.current(old, workdeck_sync.wanted(old, home))
    # The entry's own interpreter and id are kept in what it is compared with.
    other = _entry(home, "tsw-work")
    other["spawn"]["command"] = str(tmp_path / "python.exe")
    want = workdeck_sync.wanted(other, home)
    assert want["id"] == "tsw-work" and want["spawn"]["command"] == other["spawn"]["command"]
    assert workdeck_sync.current(other, want)


def _deck(**overrides: Any) -> dict[str, Any]:
    deck: dict[str, Any] = {
        "command": True,
        "supported": True,
        "running": True,
        "capabilities": ["plugin-reload", "plugin-respawn", "plugin-restart"],
        "entries": [{"id": "tsw", "current": True, "state": "ready", "commit": "new"}],
    }
    deck.update(overrides)
    return deck


def test_behind_lists_an_old_entry_or_an_old_process() -> None:
    assert workdeck_sync.behind(_deck(), "new") == []
    old_entry = _deck(entries=[{"id": "tsw", "current": False, "commit": "new"}])
    assert workdeck_sync.behind(old_entry, "new") == [
        {"id": "tsw", "why": "entry", "rewire": False}
    ]
    old_process = _deck(entries=[{"id": "tsw", "current": True, "commit": "old"}])
    assert workdeck_sync.behind(old_process, "new") == [{"id": "tsw", "why": "process"}]
    # Older than T1: no /healthz, so the commit is unknown and counts as old.
    unknown = _deck(entries=[{"id": "tsw", "current": True, "commit": None}])
    assert workdeck_sync.behind(unknown, "new") == [{"id": "tsw", "why": "process"}]
    # A daemon that does not run starts the plugin on the current code.
    assert workdeck_sync.behind(_deck(running=False, entries=old_process["entries"]), "new") == []
    older = {"command": True, "supported": False, "entries": [{"id": "tsw", "current": None}]}
    assert workdeck_sync.behind(older, "new") == [{"id": "tsw", "why": "unknown"}]
    assert workdeck_sync.behind({"command": False, "entries": []}, "new") == []


def test_an_older_workdeck_or_a_missing_capability_is_the_users_step() -> None:
    entry = [{"id": "tsw", "why": "entry"}]
    process = [{"id": "tsw", "why": "process"}]
    assert not workdeck_sync.needs_user(_deck(), entry + process)
    assert workdeck_sync.needs_user(_deck(capabilities=["plugin-restart"]), entry)
    assert not workdeck_sync.needs_user(_deck(capabilities=["plugin-restart"]), process)
    assert workdeck_sync.needs_user(_deck(capabilities=["plugin-reload"]), process)
    # The daemon does not run: replacing the entry interrupts nothing.
    assert not workdeck_sync.needs_user(_deck(running=False, capabilities=[]), entry)
    assert workdeck_sync.needs_user({"supported": False}, [{"id": "tsw", "why": "unknown"}])
    assert not workdeck_sync.needs_user(_deck(), [])


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "render": {"commit": "new"},
        "plugin": {"installed": True, "current": True},
        "dashboard": {"installed": False},
        "host_rules": [],
        "running": ["new"],
    }
    state.update(overrides)
    return state


def _restart(categories: dict[str, list[str]], state: dict[str, Any]) -> dict[str, Any] | None:
    planned = up.actions(categories, config=DEFAULTS, state=state, to="new")
    return next((a for a in planned if a["action"] == "dashboard_restart"), None)


def test_update_plan_restarts_the_dashboard_workdeck_runs_without_a_hosted_service() -> None:
    assert _restart({}, _state(workdeck=_deck())) is None
    late = _restart(
        {}, _state(workdeck=_deck(entries=[{"id": "tsw", "current": True, "commit": "old"}]))
    )
    assert late is not None and late["pending"] is True and late["who"] == "orchestrator"
    assert late["workdeck"] == [{"id": "tsw", "why": "process"}]
    assert "tsw dashboard restart" in late["how"]
    stale = _restart(
        {}, _state(workdeck=_deck(entries=[{"id": "tsw", "current": False, "commit": "new"}]))
    )
    assert stale is not None and stale["workdeck"] == [
        {"id": "tsw", "why": "entry", "rewire": False}
    ]


def test_an_older_workdeck_counts_only_when_the_dashboard_changed_and_is_the_users() -> None:
    older = {"command": True, "supported": False, "entries": [{"id": "tsw", "current": None}]}
    assert _restart({}, _state(workdeck=older)) is None
    action = _restart({"dashboard": ["tsw/host/status_app.py"]}, _state(workdeck=older))
    assert action is not None and action["pending"] is True and action["who"] == "user"
    assert action["how"] == workdeck_sync.UPDATE_WORKDECK


def test_a_hosted_service_alone_plans_as_before() -> None:
    hosted = _state(dashboard={"installed": True, "commit": "old"})
    action = _restart({}, hosted)
    assert action is not None and action["pending"] is True and "workdeck" not in action
    current = _state(dashboard={"installed": True, "commit": "new"}, workdeck=_deck())
    action = _restart({"dashboard": ["tsw/host/status.css"]}, current)
    assert action is not None and action["pending"] is False


def test_a_workdeck_that_reports_its_entries_needs_no_reinstall_for_them() -> None:
    stale = {"workdeck_stale": True}
    planned = up.actions({}, config=DEFAULTS, state=_state(setup=stale, workdeck=_deck()), to="new")
    assert "reinstall" not in {a["action"] for a in planned}
    older = {"command": True, "supported": False, "entries": []}
    planned = up.actions({}, config=DEFAULTS, state=_state(setup=stale, workdeck=older), to="new")
    assert next(a for a in planned if a["action"] == "reinstall")["pending"] is True


def test_a_changed_label_endpoint_or_a_failed_query_is_the_users_step() -> None:
    rewire = _deck(entries=[{"id": "tsw", "current": False, "rewire": True, "commit": "new"}])
    action = _restart({}, _state(workdeck=rewire))
    assert action is not None and action["who"] == "user"
    assert action["how"] == workdeck_sync.REWIRE
    # the daemon does not run: replacing the entry restarts nothing
    stopped = {**rewire, "running": False}
    assert workdeck_sync.user_step(stopped, workdeck_sync.behind(stopped, "new")) is None
    failed = {"command": True, "supported": False, "error": "workdeck plugin list 失败（退出码 1）"}
    assert workdeck_sync.behind(failed, "new") == [{"id": None, "why": "error"}]
    # never filtered by the commits: the state cannot be checked (self-review r2 F5)
    for categories in ({}, {"dashboard": ["tsw/host/status_app.py"]}):
        action = _restart(categories, _state(workdeck=failed))
        assert action is not None and action["pending"] is True and action["who"] == "user"
        assert "plugin list" in action["how"]
