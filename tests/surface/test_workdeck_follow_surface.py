"""The Dashboard workdeck starts follows a tsw update, as separate processes (DN006 §9.8.2, T382).

``tsw status serve`` answers ``/healthz`` (T1) and, started the way workdeck starts it again
(``WORKDECK_PLUGIN_RESPAWN=1``), ends once a newer tsw rebuilt the projection (T7);
``tsw dashboard restart`` and ``tsw host update-plan`` read and update workdeck through the
stand-in ``tests/fixtures/fake_workdeck.py`` (simulated); a write with a stale page token is
refused with ``token_invalid`` (T6).
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.setup_harness import fake_workdeck, workdeck_calls
from tests.support import child_env, run_tsw, slack
from tests.surface.test_direct_surface import _serve
from tsw.home import Home
from tsw.host import dashboard_service, workdeck
from tsw.host.version import REPO_ROOT, head
from tsw.ledger import Ledger
from tsw.projection import REDUCER_VERSION

mark = pytest.mark
UC = "UC-HOST-011"


def _json(proc: Any) -> dict[str, Any]:
    stream = proc.stdout if proc.returncode == 0 else proc.stderr
    return json.loads(stream.strip().splitlines()[-1])


def _start(env: dict[str, str]) -> tuple[subprocess.Popen[str], int]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "tsw", "status", "serve", "--no-open"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**env, "PYTHONUNBUFFERED": "1"},
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line.startswith("TaskSteward Dashboard："), line
    return proc, int(line.split("127.0.0.1:")[1].split("/")[0])


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
    proc.wait(timeout=slack(30))
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


@mark.use_case(UC)
def test_status_serve_answers_healthz_without_a_token(home: Home) -> None:
    for app in _serve("status", "serve"):
        found = dashboard_service.health(app.port)
        assert found is not None
        current = head()
        assert found["commit"] == (current or {}).get("commit")
        assert found["home_key"] == dashboard_service.home_key(home)
        assert found["service"] == "tsw-dashboard" and found["started_at"]


@mark.use_case(UC)
def test_a_stale_page_token_is_refused_with_its_own_reason(home: Home) -> None:
    for app in _serve("status", "serve"):
        # Signed in (the cookie), but the page's header token is another start's.
        _, headers, _ = app.request("GET", f"/?token={app.token}")
        app.cookie = headers.get("Set-Cookie", "").split(";")[0]
        assert app.cookie
        status, _, raw = app.request(
            "POST",
            "/api/tasks/T001/accept",
            {},
            {
                "X-TSW-Token": "from-a-page-before-the-restart",
                "Origin": f"http://127.0.0.1:{app.port}",
            },
        )
        body = json.loads(raw)
        assert status == 403 and body["reason"] == "token_invalid"
        assert "刷新页面" in body["message"]


@mark.use_case(UC)
def test_a_respawned_dashboard_ends_once_the_projection_is_newer(home: Home) -> None:
    with Ledger(home).projection.connection():
        pass
    base = child_env(TSW_OUTDATED_CHECK_SECONDS="0.2")
    respawned, _ = _start({**base, workdeck.RESPAWN_ENV: "1"})
    plain, plain_port = _start(base)
    try:
        path = home.cache_dir / "state.sqlite"
        conn = sqlite3.connect(path)
        with conn:
            conn.execute(
                "UPDATE meta SET value = ? WHERE key = 'reducer_version'",
                (str(REDUCER_VERSION + 1),),
            )
        conn.close()
        deadline = time.monotonic() + slack(30)
        while respawned.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        assert respawned.poll() == 0
        assert respawned.stdout is not None
        assert "由 workdeck 用当前代码重新启动" in respawned.stdout.read()
        # Started without workdeck's word, it keeps running (and keeps answering).
        assert plain.poll() is None and dashboard_service.health(plain_port) is not None
    finally:
        _stop(respawned)
        _stop(plain)


def _deck(home: Home, tmp_path: Path, *, modern: bool) -> tuple[dict[str, str], Path]:
    env = child_env()
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = fake_workdeck(tmp_path, env)
    value = workdeck.manifest(home.root, python=sys.executable, checkout=REPO_ROOT)
    entry = {k: v for k, v in value.items() if k not in ("workdeckPlugin", "senders")}
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"plugins": [entry]}), encoding="utf-8")
    if modern:
        env.update(FAKE_WORKDECK_JSON="1", FAKE_WORKDECK_RUNNING="1")
    env["TSW_DASHBOARD_WAIT_SECONDS"] = "0.5"
    return env, config


@mark.use_case(UC)
def test_dashboard_restart_replaces_this_data_directorys_entry(home: Home, tmp_path: Path) -> None:
    env, config = _deck(home, tmp_path, modern=True)
    # workdeck's daemon is not running: it starts the plugin on the new entry when it starts, so
    # there is no process whose commit to wait for
    del env["FAKE_WORKDECK_RUNNING"]
    proc = run_tsw("dashboard", "restart", "--json", env=env)
    out = _json(proc)
    assert proc.returncode == 0, proc.stderr
    assert out["installed"] is False
    assert [e["result"] for e in out["workdeck"]["entries"]] == ["replaced"]
    saved = json.loads(config.read_text(encoding="utf-8"))["plugins"][0]
    assert saved["senders"] == [{"from": "tsw-dashboard", "color": workdeck.ACCENT}]
    assert any(c.endswith("--replace") for c in workdeck_calls(tmp_path))
    # A worker may not run it (unchanged rule, CC008 §5.7).
    worker = run_tsw(
        "dashboard", "restart", "--json", env={**env, "CLAUDE_CODE_HOST_SESSION_ID": "w-1"}
    )
    assert worker.returncode != 0


@mark.use_case(UC)
def test_update_plan_reports_workdeck_and_an_older_one_is_the_users_step(
    home: Home, tmp_path: Path
) -> None:
    env, _ = _deck(home, tmp_path, modern=True)
    proc = run_tsw("host", "update-plan", "--from", "HEAD", "--to", "HEAD", "--json", env=env)
    out = _json(proc)
    assert proc.returncode == 0, proc.stderr
    deck = out["state"]["workdeck"]
    assert deck["supported"] is True and deck["entries"][0]["current"] is False
    action = next(a for a in out["actions"] if a["action"] == "dashboard_restart")
    assert action["pending"] is True and action["who"] == "orchestrator"
    assert action["workdeck"][0]["why"] == "entry"
    assert "dashboard_restart" in out["pending"]
    older_env, _ = _deck(home, tmp_path / "older", modern=False)
    older = _json(
        run_tsw("host", "update-plan", "--from", "HEAD", "--to", "HEAD", "--json", env=older_env)
    )
    assert older["state"]["workdeck"]["supported"] is False
    # No Dashboard change between HEAD and HEAD: an older workdeck is not asked about.
    assert "dashboard_restart" not in {a["action"] for a in older["actions"]}
    restart = _json(run_tsw("dashboard", "restart", "--json", env=older_env))
    assert restart["workdeck"]["done"] is False
    assert "workdeck update" in restart["workdeck"]["user_step"]
