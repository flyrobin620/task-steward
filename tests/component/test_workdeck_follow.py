"""The Dashboard workdeck starts, and its entry there, follow a tsw update (DN006 §9.8.2, T382).

On real files, sockets and subprocesses. workdeck is the stand-in
``tests/fixtures/fake_workdeck.py`` (simulated: ``FAKE_WORKDECK_JSON`` for a workdeck with
W2–W4); the process workdeck runs is a ``/healthz`` stand-in reporting the commit the stand-in
wrote when it "restarted" it. The projection check of T7 runs on a real projection file.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
from collections.abc import Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.setup_harness import fake_workdeck, workdeck_calls
from tsw.home import Home
from tsw.host import dashboard_service, status_app, workdeck, workdeck_sync
from tsw.host.version import REPO_ROOT, head
from tsw.ledger import Ledger
from tsw.projection import REDUCER_VERSION, stored_version
from tsw.setup.record import InstallRecord

mark = pytest.mark
UC = "UC-HOST-011"
OLD = "0" * 40


def _head() -> str:
    found = head()
    assert found is not None
    return str(found["commit"])


class Instance:
    """The Dashboard process workdeck runs: answers ``/healthz`` with the commit in ``file``."""

    def __init__(self, home: Home, file: Path) -> None:
        key = dashboard_service.home_key(home)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps(
                    {
                        "service": dashboard_service.SERVICE_NAME,
                        "commit": file.read_text(encoding="utf-8") or None,
                        "home_key": key,
                    }
                ).encode("utf-8")
                self.send_response(HTTPStatus.OK if self.path == "/healthz" else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.upstream = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _entry(home: Home, plugin_id: str = "tsw", **drop: bool) -> dict[str, Any]:
    value = workdeck.manifest(
        home.root, python=sys.executable, checkout=REPO_ROOT, plugin_id=plugin_id
    )
    return {k: v for k, v in value.items() if k != "workdeckPlugin" and not drop.get(k)}


@pytest.fixture
def deck(home: Home, tmp_path: Path) -> Iterator[tuple[dict[str, str], Path, Path]]:
    """A workdeck with W2–W4 whose daemon runs this data directory's Dashboard (old commit)."""
    env = dict(os.environ)
    config = fake_workdeck(tmp_path, env)
    health = tmp_path / "instance-commit.txt"
    health.write_text(OLD, encoding="utf-8")
    instance = Instance(home, health)
    status = tmp_path / "workdeck-status.json"
    status.write_text(json.dumps({"tsw": {"state": "ready", "upstream": instance.upstream}}))
    env.update(
        FAKE_WORKDECK_JSON="1",
        FAKE_WORKDECK_RUNNING="1",
        FAKE_WORKDECK_STATUS=str(status),
        FAKE_WORKDECK_HEALTH=str(health),
        FAKE_WORKDECK_NEW_COMMIT=_head(),
        TSW_DASHBOARD_WAIT_SECONDS="10",
    )
    try:
        yield env, config, health
    finally:
        instance.close()


def _configure(config: Path, *entries: dict[str, Any]) -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"plugins": list(entries)}), encoding="utf-8")


@mark.use_case(UC)
def test_an_old_entry_is_replaced_and_only_that_plugin_restarts(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, health = deck
    old = _entry(home, files=True, senders=True)
    _configure(config, old)
    found = workdeck_sync.state(home, env)
    assert found["supported"] is True and found["running"] is True
    assert found["entries"] == [
        {
            "id": "tsw",
            "current": False,
            "rewire": False,
            "state": "ready",
            "error": None,
            "started_at": None,
            "commit": OLD,
        }
    ]
    result = workdeck_sync.restart(home, env)
    assert result["done"] is True, result
    assert [e["result"] for e in result["entries"]] == ["replaced"]
    saved = json.loads(config.read_text(encoding="utf-8"))["plugins"]
    assert saved == [_entry(home)]
    assert health.read_text(encoding="utf-8") == _head()
    calls = workdeck_calls(tmp_path)
    assert any(c.startswith("plugin add ") and c.endswith(" --replace") for c in calls)
    assert not any(c.startswith("plugin restart") for c in calls)
    assert workdeck_sync.behind(workdeck_sync.state(home, env), _head()) == []


@mark.use_case(UC)
def test_a_current_entry_on_an_old_commit_restarts_that_plugin_only(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, health = deck
    _configure(config, _entry(home))
    result = workdeck_sync.restart(home, env)
    assert result["done"] is True, result
    assert result["entries"] == [
        {"id": "tsw", "result": "restarted", "why": "process", "output": ["[restart] tsw ready"]}
    ]
    assert health.read_text(encoding="utf-8") == _head()
    assert not any(c.startswith("plugin add") for c in workdeck_calls(tmp_path))
    # Nothing left to do: a second run changes nothing.
    again = workdeck_sync.restart(home, env)
    assert again["done"] is True and [e["result"] for e in again["entries"]] == ["current"]


@mark.use_case(UC)
def test_entries_are_found_by_data_directory_without_an_install_record(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, _ = deck
    other_home = tmp_path / "other-home"
    other = workdeck.manifest(other_home, python=sys.executable, checkout=REPO_ROOT, plugin_id="o")
    other.pop("workdeckPlugin")
    mine = _entry(home, "tsw-work", senders=True)
    _configure(config, other, mine)
    assert InstallRecord.load(env).step("workdeck") == {}
    found = workdeck_sync.state(home, env)
    assert [e["id"] for e in found["entries"]] == ["tsw-work"]
    assert found["entries"][0]["current"] is False
    result = workdeck_sync.restart(home, env)
    assert [e["id"] for e in result["entries"]] == ["tsw-work"]
    saved = {p["id"]: p for p in json.loads(config.read_text(encoding="utf-8"))["plugins"]}
    assert saved["o"] == other and saved["tsw-work"] == _entry(home, "tsw-work")


@mark.use_case(UC)
def test_a_missing_capability_is_reported_and_nothing_is_changed(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, health = deck
    env["FAKE_WORKDECK_CAPS"] = "none"
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.2"
    _configure(config, _entry(home, files=True))
    result = workdeck_sync.restart(home, env)
    assert result["done"] is False
    assert result["entries"] == [{"id": "tsw", "result": "not_supported", "why": "entry"}]
    assert result["user_step"] == workdeck_sync.UPDATE_WORKDECK
    calls = workdeck_calls(tmp_path)
    assert not any(c.startswith(("plugin add", "plugin restart")) for c in calls)
    assert health.read_text(encoding="utf-8") == OLD


@mark.use_case(UC)
def test_an_older_workdeck_is_found_in_its_text_list_and_left_alone(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, _ = deck
    del env["FAKE_WORKDECK_JSON"]
    _configure(config, _entry(home, files=True))
    found = workdeck_sync.state(home, env)
    assert found["supported"] is False
    assert found["entries"] == [{"id": "tsw", "current": None, "state": None, "commit": None}]
    result = workdeck_sync.restart(home, env)
    assert result["done"] is False and result["user_step"] == workdeck_sync.UPDATE_WORKDECK
    assert not any(c.startswith("plugin add") for c in workdeck_calls(tmp_path))


@mark.use_case(UC)
def test_a_stopped_daemon_gets_the_new_entry_and_no_workdeck_is_skipped(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, _ = deck
    del env["FAKE_WORKDECK_RUNNING"]
    env["FAKE_WORKDECK_CAPS"] = "none"
    _configure(config, _entry(home, senders=True))
    result = workdeck_sync.restart(home, env)
    assert result["done"] is True and [e["result"] for e in result["entries"]] == ["replaced"]
    no_deck = {
        **env,
        "PATH": os.pathsep.join(
            p for p in env["PATH"].split(os.pathsep) if "workdeck-bin" not in p
        ),
    }
    assert workdeck_sync.restart(home, no_deck) == {
        "done": True,
        "skipped": "本机没有 workdeck 命令",
    }


@mark.use_case(UC)
def test_replacing_an_entry_the_install_added_records_its_digest(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    env, config, _ = deck
    _configure(config, _entry(home, files=True))
    record = InstallRecord.load(env)
    record.finish("workdeck", id="tsw", added=True, digest="old")
    workdeck_sync.restart(home, env)
    wanted = workdeck.manifest(home.root, python=sys.executable, checkout=REPO_ROOT)
    assert InstallRecord.load(env).step("workdeck")["digest"] == workdeck.digest(wanted)


@mark.use_case(UC)
def test_a_projection_newer_than_the_code_is_seen_read_only(home: Home) -> None:
    ledger = Ledger(home)
    with ledger.projection.connection():
        pass
    path = home.cache_dir / "state.sqlite"
    assert stored_version(path) == REDUCER_VERSION
    assert status_app.outdated(home) is None
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE meta SET value = ? WHERE key = 'reducer_version'", (str(REDUCER_VERSION + 1),)
        )
    conn.close()
    before = path.stat().st_mtime_ns
    assert status_app.outdated(home) == REDUCER_VERSION + 1
    assert path.stat().st_mtime_ns == before
    assert stored_version(home.cache_dir / "missing.sqlite") is None


@mark.use_case(UC)
def test_a_changed_label_endpoint_is_the_users_step_not_a_daemon_restart(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # workdeck restarts its whole daemon for a changed label endpoint (self-review r1 F1)
    env, config, health = deck
    _configure(config, _entry(home, labels=True))
    found = workdeck_sync.state(home, env)
    assert found["entries"][0]["current"] is False and found["entries"][0]["rewire"] is True
    result = workdeck_sync.restart(home, env)
    assert result["done"] is False and result["failed"] is False
    assert result["entries"] == [{"id": "tsw", "result": "not_supported", "why": "entry"}]
    assert not any(c.startswith("plugin add") for c in workdeck_calls(tmp_path))
    # the step names a manifest written for this entry: its id, interpreter, this data directory
    written = workdeck_sync.rewire_file(env, home, "tsw")
    assert f'workdeck plugin add "{written}" --replace' in result["user_step"]
    assert json.loads(written.read_text(encoding="utf-8")) == workdeck.manifest(
        home.root, python=sys.executable, checkout=REPO_ROOT
    )
    late = workdeck_sync.behind(found, _head())
    assert workdeck_sync.user_step(found, late) == workdeck_sync.REWIRE
    assert health.read_text(encoding="utf-8") == OLD


@mark.use_case(UC)
def test_an_older_workdecks_text_list_finds_a_data_directory_with_spaces(
    tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # the text joins the arguments with spaces and does not quote them (self-review r1 F2)
    env, config, _ = deck
    del env["FAKE_WORKDECK_JSON"]
    spaced = tmp_path / "Jane Doe" / "tsw-home"
    spaced.mkdir(parents=True)
    value = workdeck.manifest(spaced, python=sys.executable, checkout=REPO_ROOT)
    value.pop("workdeckPlugin")
    _configure(config, value)
    program = workdeck_sync.command(env)
    assert program is not None
    assert workdeck_sync._text_entries(program, env, spaced) == ["tsw"]  # pyright: ignore[reportPrivateUsage]
    assert workdeck_sync._text_entries(program, env, tmp_path / "Jane") == []  # pyright: ignore[reportPrivateUsage]


@mark.use_case(UC)
def test_a_failed_workdeck_query_is_unknown_never_no_entry(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # self-review r1 F3: a failing `plugin list` is not "nothing to do"
    env, config, _ = deck
    _configure(config, _entry(home))
    env["FAKE_WORKDECK_FAIL"] = "list"
    found = workdeck_sync.state(home, env)
    assert found["error"] and found["entries"] == []
    assert workdeck_sync.behind(found, _head()) == [{"id": None, "why": "error"}]
    result = workdeck_sync.restart(home, env)
    assert result["done"] is False and "workdeck plugin list" in result["user_step"]


@mark.use_case(UC)
def test_a_failed_sync_fails_the_restart_action(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # self-review r1 F4: `tsw host update` records dashboard_restart as failed, not done
    env, config, _ = deck
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.2"
    _configure(config, _entry(home, senders=True))
    env["FAKE_WORKDECK_FAIL"] = "add"
    out = workdeck_sync.restart_all(home, env, 1)
    assert out["ok"] is False and out["workdeck"]["done"] is False
    assert [e["result"] for e in out["workdeck"]["entries"]] == ["failed"]
    # waiting on the user's step is not a failure of the action
    env["FAKE_WORKDECK_CAPS"] = "none"
    del env["FAKE_WORKDECK_FAIL"]
    waiting = workdeck_sync.restart_all(home, env, 1)
    assert "ok" not in waiting and waiting["workdeck"]["user_step"]


@mark.use_case(UC)
def test_a_custom_id_gets_its_own_manifest_and_a_failure_beside_a_user_step_still_fails(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # self-review r2 F6: the manual step keeps the entry's id and this data directory (another
    # data directory may hold the plugin "tsw"); F7: a real failure is not hidden by it
    env, config, _ = deck
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.2"
    other = workdeck.manifest(tmp_path / "other-home", python=sys.executable, checkout=REPO_ROOT)
    other.pop("workdeckPlugin")
    _configure(
        config, other, _entry(home, "tsw-work", labels=True), _entry(home, "tsw-b", senders=True)
    )
    env["FAKE_WORKDECK_FAIL"] = "add"
    out = workdeck_sync.restart_all(home, env, 1)
    deck_out = out["workdeck"]
    assert {e["id"]: e["result"] for e in deck_out["entries"]} == {
        "tsw-work": "not_supported",
        "tsw-b": "failed",
    }
    assert out["ok"] is False and deck_out["failed"] is True
    written = workdeck_sync.rewire_file(env, home, "tsw-work")
    assert str(written) in deck_out["user_step"]
    value = json.loads(written.read_text(encoding="utf-8"))
    assert value["id"] == "tsw-work" and workdeck_sync.ours(value, home.root)
    # the other data directory's "tsw" is untouched
    assert json.loads(config.read_text(encoding="utf-8"))["plugins"][0] == other


@mark.use_case(UC)
def test_a_restarted_plugin_still_on_the_old_commit_fails_beside_a_user_step(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # PR #116 review: waiting for the user on one entry does not hide another that the restart
    # did not bring to HEAD
    env, config, _ = deck
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.5"
    env["FAKE_WORKDECK_NEW_COMMIT"] = OLD  # the restarted process still runs the old code
    status = Path(env["FAKE_WORKDECK_STATUS"])
    upstream = json.loads(status.read_text(encoding="utf-8"))["tsw"]
    status.write_text(json.dumps({"tsw-a": upstream, "tsw-b": upstream}), encoding="utf-8")
    _configure(config, _entry(home, "tsw-a", labels=True), _entry(home, "tsw-b"))
    out = workdeck_sync.restart_all(home, env, 1)
    results = {e["id"]: e for e in out["workdeck"]["entries"]}
    assert results["tsw-a"]["result"] == "not_supported"
    assert (results["tsw-b"]["result"], results["tsw-b"]["why"]) == (
        "failed",
        "not_current_after_wait",
    )
    assert out["ok"] is False and out["workdeck"]["user_step"]


@mark.use_case(UC)
def test_a_daemon_that_stops_during_the_restart_is_not_done(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # PR #116 review: a stopped daemon reports no process, which is not a confirmed HEAD
    env, config, _ = deck
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.5"
    env["FAKE_WORKDECK_STOPS"] = str(tmp_path / "stopped")
    _configure(config, _entry(home))
    result = workdeck_sync.restart(home, env)
    assert (tmp_path / "stopped").exists()
    assert result["done"] is False and result["failed"] is True
    assert result["entries"][0]["why"] == "not_current_after_wait"


@mark.use_case(UC)
def test_each_handled_entry_is_judged_on_its_own(
    home: Home, tmp_path: Path, deck: tuple[dict[str, str], Path, Path]
) -> None:
    # self-review r4 F8: one entry left to the user, or one that stayed old, does not make the
    # entry that reached HEAD a failure
    env, config, health = deck
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "1"
    stuck_file = tmp_path / "stuck-commit.txt"
    stuck_file.write_text(OLD, encoding="utf-8")
    stuck = Instance(home, stuck_file)  # its process never gets the new code
    status = Path(env["FAKE_WORKDECK_STATUS"])
    moving = json.loads(status.read_text(encoding="utf-8"))["tsw"]
    try:
        status.write_text(
            json.dumps(
                {
                    "tsw-a": moving,
                    "tsw-b": moving,
                    "tsw-c": {"state": "ready", "upstream": stuck.upstream},
                }
            ),
            encoding="utf-8",
        )
        # tsw-a waits on the user; tsw-b is restarted and reaches HEAD
        _configure(config, _entry(home, "tsw-a", labels=True), _entry(home, "tsw-b"))
        out = workdeck_sync.restart_all(home, env, 1)
        results = {e["id"]: e["result"] for e in out["workdeck"]["entries"]}
        assert results == {"tsw-a": "not_supported", "tsw-b": "restarted"}
        assert "ok" not in out and out["workdeck"]["failed"] is False
        assert out["workdeck"]["user_step"]
        # tsw-b reaches HEAD, tsw-c stays old: only tsw-c failed
        health.write_text(OLD, encoding="utf-8")
        _configure(config, _entry(home, "tsw-b"), _entry(home, "tsw-c"))
        out = workdeck_sync.restart_all(home, env, 1)
        results = {e["id"]: e["result"] for e in out["workdeck"]["entries"]}
        assert results == {"tsw-b": "restarted", "tsw-c": "failed"}
        assert out["ok"] is False
    finally:
        stuck.close()
