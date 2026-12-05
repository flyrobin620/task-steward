"""The fake host (``tests/fixtures/fake_host``) on what the PR review of T405 found: a new data
directory's host defaults, stale binding marks, the Dashboard without delivery, and the tools'
host options (DN049 §3.3, §3.7–§3.9)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_fake_host import fake_harness
from tests.machine_harness import MACHINE
from tools import gate, live
from tsw import cli, lease
from tsw.config import load_config
from tsw.errors import TswError
from tsw.home import Home, open_home
from tsw.host import new_task
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server
from tsw.plugins import registry, words

pytestmark = pytest.mark.use_case("UC-HOST-015")


@pytest.fixture(autouse=True)
def fake_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TSW_PLUGINS", "tests.fixtures.fake_host")
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def test_init_with_a_host_starts_from_that_hosts_defaults(tmp_path: Path) -> None:
    root = tmp_path / "fake-home"
    assert cli.main(["init", "--home", str(root), "--host", "fake-host"]) == 0
    config = load_config(open_home(root))
    assert config.valid, config.problems
    assert config.get("plugins.host_integration") == "fake-host"
    assert config.get("roles.worker.session") == "fake-app"
    assert config.get("update.auto_on_app_close") is False


def test_a_session_whose_mark_went_stale_is_revoked_not_the_main_session(home: Home) -> None:
    h = fake_harness(home, None)
    registry.host("fake-host").render_instructions(home)
    h.register("T001")
    h.plan("T001")
    started = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    data = started["events"][0]["data"]
    server = Server(home, {SESSION_ENV: "fake-w7"}, home.root)
    server.machine = MACHINE
    assert server.call("whoami", {"binding": data["binding"]})["pending"] is True
    # The main session found no session and gave this generation up.
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="not_created",
    )
    with h.ledger.view() as conn:
        who = resolve(conn, home, {SESSION_ENV: "fake-w7"}, home.root)
    assert who.role == "revoked"  # never the main session, though it is in the data directory
    # A mark that no longer waits for a session cannot be named.
    with pytest.raises(TswError) as stale:
        Server(home, {SESSION_ENV: "fake-w8"}, home.root).call(
            "whoami", {"binding": data["binding"]}
        )
    assert stale.value.details["reason"] == "binding_stale"


def test_a_host_without_delivery_says_so_instead_of_asking_to_reopen(home: Home) -> None:
    h = fake_harness(home, None)
    body = {"text": "新任务：做一件事", "command_id": "cmd-fake-0001"}
    with words.using(registry.host("fake-host")):
        status, result = new_task.Requests().send(h.ledger, h.config, body)
    assert status == 409 and result["code"] == "unsupported"
    assert "不能把消息投递到运行中的会话" in result["message"]


def test_the_gate_with_one_host_leaves_other_hosts_coverage_to_the_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def coverage(*_: Any) -> tuple[list[str], list[str], dict[str, Any]]:
        return ["UC-X-001: 缺少 component 层级"], [], {}

    monkeypatch.setattr(gate.catalog_check, "check_coverage", coverage)

    def static(self: gate.Gate) -> list[str]:
        del self
        return []

    monkeypatch.setattr(gate.Gate, "_static_catalog", static)
    checked = gate.Gate(tmp_path)
    monkeypatch.setattr(gate, "HOST", ["claude-code"])
    checked.catalog({"component"})
    assert checked.steps["catalog"]["status"] == "passed"
    monkeypatch.setattr(gate, "HOST", [])
    full = gate.Gate(tmp_path)
    full.catalog({"component"})
    assert full.steps["catalog"]["status"] == "failed"  # the full run still checks it


def test_live_finds_the_scenario_after_its_global_options() -> None:
    assert live._scenario_arg(["--runs-dir", "d:/x", "host-e2e", "prepare"]) == "host-e2e"  # pyright: ignore[reportPrivateUsage]
    assert live._scenario_arg(["--runs-dir=d:/x", "reviewer"]) == "reviewer"  # pyright: ignore[reportPrivateUsage]
    assert json.loads(json.dumps(live.scenario_host("host-e2e"))) == "claude-code"
