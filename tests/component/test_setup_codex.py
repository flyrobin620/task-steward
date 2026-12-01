"""``tsw setup`` for a Codex data directory (CX006 §8, T371 S3) on real files, git and processes.

Each test installs from its own committed product checkout into a temporary user profile whose
``CODEX_HOME`` is the test's: ``codex`` is the stand-in ``tests/fixtures/fake_codex.py``
(simulated: its ``plugin``/``login`` commands and the app-server's ``hooks/list`` and
``mcpServerStatus/list`` in the shapes codex-cli 0.163.0 printed); the files, ``config.toml``,
git, the shims, the data directory, ``host render`` and the MCP handshake are real. No test
touches the user's own ``~/.codex``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import CODEX_CONFIG, FakeCodex
from tests.setup_harness import (
    claude_calls,
    make_product,
    record,
    run_setup,
    settings,
    setup_env,
    write_answers,
)
from tsw.home import init_home, open_home
from tsw.host import codex_host

UC = "UC-CODEX-005"
POC = (
    "# my settings\r\n"
    'model = "gpt-6-astra"\r\n'
    "\r\n"
    "[mcp_servers.tsw]\r\n"
    "command = 'C:\\\\poc\\\\python.exe'\r\n"
    'args = ["-X", "utf8", "C:\\\\poc\\\\tsw_launch.py", "mcp"]\r\n'
    "\r\n"
    "[mcp_servers.tsw.env]\r\n"
    "TSW_HOME = 'C:\\\\poc-home'\r\n"
    "\r\n"
    "[mcp_servers.browser]\r\n"
    'command = "npx"\r\n'
)
WITHOUT_POC = (
    '# my settings\r\nmodel = "gpt-6-astra"\r\n\r\n[mcp_servers.browser]\r\ncommand = "npx"\r\n'
)


@pytest.fixture
def product(tmp_path: Path) -> Path:
    return make_product(tmp_path)


@pytest.fixture
def fake(tmp_path: Path) -> FakeCodex:
    return FakeCodex(tmp_path / "fake-codex")


@pytest.fixture
def env(tmp_path: Path, fake: FakeCodex) -> dict[str, str]:
    """The setup environment with the stand-in ``codex`` first on PATH; ``CODEX_HOME`` is the
    test's own folder (``isolated_env``)."""
    values = setup_env(tmp_path, **fake.env())
    values["PATH"] = fake.path(values["PATH"])
    codex_home = Path(values["CODEX_HOME"])
    assert codex_home.is_relative_to(tmp_path)
    codex_home.mkdir(parents=True, exist_ok=True)
    return values


def codex_answers(tmp_path: Path, home: Path) -> Path:
    return write_answers(tmp_path, home, host="codex")


def install(product: Path, answers: Path, env: dict[str, str]) -> tuple[int, dict[str, Any], str]:
    return run_setup(product, "install", "--answers", str(answers), "--no-browser", env=env)


def codex_calls(fake: FakeCodex) -> list[str]:
    """The ``plugin`` commands the stand-in ran (not the read-only lists)."""
    if not fake.log.is_file():
        return []
    calls = [json.loads(line) for line in fake.log.read_text(encoding="utf-8").splitlines()]
    return [
        " ".join(c["argv"])
        for c in calls
        if "argv" in c and c["argv"][:1] == ["plugin"] and "list" not in c["argv"]
    ]


def config(env: dict[str, str]) -> Path:
    return Path(env["CODEX_HOME"]) / "config.toml"


def checks(out: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["check"]: c for c in out["verify"]["checks"]}


@pytest.mark.use_case(UC)
def test_a_codex_install_registers_the_plugin_and_replaces_the_poc_entry(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    home = tmp_path / "data"
    config(env).write_bytes(POC.encode("utf-8"))
    code, out, text = install(product, codex_answers(tmp_path, home), env)
    assert code == 0, text
    # No Claude Code plugin or user settings for a Codex data directory.
    assert [s["step"] for s in out["steps"]] == [
        "machine",
        "shim",
        "path",
        "home",
        "render",
        "codex",
        "dashboard",
        "workdeck",
    ]
    assert claude_calls(tmp_path) == [] and settings(env) == {}
    source = home / "codex" / "marketplace"
    assert codex_calls(fake) == [
        f"plugin marketplace add {source} --json",
        "plugin add task-steward@task-steward-local --json",
    ]
    step = {s["step"]: s for s in out["steps"]}["codex"]
    assert any("信任" in a for a in step["actions"]) and "信任" in step["manual"]
    # The POC entry is gone, backed up next to the file; the rest is as it was (CRLF kept),
    # and what Codex itself added stays.
    text_now = config(env).read_bytes().decode("utf-8")
    assert text_now.startswith(WITHOUT_POC)
    assert "[mcp_servers.tsw" not in text_now
    assert "[marketplaces.task-steward-local]" in text_now
    assert '[plugins."task-steward@task-steward-local"]' in text_now
    backup = Path(step["user_entry"]["backup"])
    # The backup is the file as it was just before the removal (Codex's own tables included).
    assert backup.parent == config(env).parent
    assert backup.read_bytes().startswith(POC.encode("utf-8"))
    assert b"[marketplaces.task-steward-local]" in backup.read_bytes()
    assert step["user_entry"]["removed"] == ["[mcp_servers.tsw]", "[mcp_servers.tsw.env]"]
    # The data directory: a Codex configuration and the Codex render.
    layer = json.loads((home / "config" / "task-steward.json").read_text(encoding="utf-8"))
    assert layer["plugins"]["host_integration"] == "codex"
    assert layer["roles"]["orchestrator"]["session"] == "codex-app-server"
    assert layer["roles"]["worker"]["session"] == "codex-app-server"
    assert layer["routine"] == {"enabled": False}
    assert (home / "AGENTS.md").is_file() and not (home / "CLAUDE.md").exists()
    mcp = json.loads((home / codex_host.PLUGIN_MCP).read_text(encoding="utf-8"))
    assert Path(mcp["mcpServers"]["tsw"]["args"][3]).is_relative_to(product)
    # Ownership recorded before the change, the backup after it.
    owned = record(env)["steps"]["codex"]
    assert owned["marketplace_before"] is None and owned["installed_before"] is False
    assert owned["backups"] == [str(backup)] and owned["state"] == "done"
    # The checks: everything in place; the hooks wait for the user's trust (not a failure yet).
    found = checks(out)
    for name in ("codex_marketplace", "codex_plugin", "codex_user_entry", "codex_mcp"):
        assert found[name]["ok"] is True, found[name]
    assert found["codex_hooks"]["ok"] is None
    assert found["codex_hooks"]["detail"]["trust"] == "untrusted"
    assert found["runtime_handshake"]["ok"] is True
    assert "plugin_source" not in found and "user_settings" not in found
    assert out["verify"]["ok"] is True
    assert out["start_command"] == "$orchestrate" and "Codex app" in out["next"]
    # The login's output (it shows part of an API key) is never passed on.
    assert "sk-fake" not in text


@pytest.mark.use_case(UC)
def test_a_second_codex_install_changes_nothing_and_sees_the_trust(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    answers = codex_answers(tmp_path, tmp_path / "data")
    assert install(product, answers, env)[0] == 0
    before = codex_calls(fake)
    trusted = {**env, "FAKE_CODEX_HOOKS_TRUST": "trusted"}
    code, out, text = install(product, answers, trusted)
    assert code == 0, text
    assert {s["step"]: s for s in out["steps"]}["codex"]["state"] == "ok"
    assert codex_calls(fake) == before  # no marketplace or plugin command again
    assert checks(out)["codex_hooks"]["ok"] is True
    # After the reload an untrusted hook fails the check.
    code, out, _ = run_setup(product, "verify", "--after-reload", env=env)
    found = {c["check"]: c for c in out["checks"]}
    assert code == 3 and found["codex_hooks"]["ok"] is False
    assert "信任" in found["codex_hooks"]["detail"]["note"]


@pytest.mark.use_case(UC)
def test_a_failed_plugin_add_stops_the_install_and_a_rerun_finishes_it(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    answers = codex_answers(tmp_path, tmp_path / "data")
    code, out, _ = install(product, answers, {**env, "FAKE_CODEX_PLUGIN_FAIL": "plugin add"})
    assert code != 0
    assert out["details"]["reason"] == "codex_failed" and out["details"]["step"] == "codex"
    assert "failed" in " ".join(out["details"]["output"])
    owned = record(env)["steps"]["codex"]
    assert owned["state"] == "started" and owned["marketplace_before"] is None
    code, out, text = install(product, answers, env)
    assert code == 0, text
    # The marketplace was registered by the first run: only the plugin is added now.
    assert codex_calls(fake)[-1] == "plugin add task-steward@task-steward-local --json"
    assert sum("marketplace add" in c for c in codex_calls(fake)) == 1
    # The ownership the first run recorded is kept: the marketplace is ours.
    assert record(env)["steps"]["codex"]["marketplace_before"] is None


@pytest.mark.use_case(UC)
def test_uninstall_takes_back_the_plugin_and_marketplace_but_not_the_poc_entry(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    config(env).write_bytes(POC.encode("utf-8"))
    assert install(product, codex_answers(tmp_path, tmp_path / "data"), env)[0] == 0
    shims = Path(env["TSW_STATE_DIR"]) / "bin"
    # A failing removal stops the uninstall before the shims and PATH.
    failing = {**env, "FAKE_CODEX_PLUGIN_FAIL": "plugin remove"}
    code, out, _ = run_setup(product, "uninstall", "--yes", env=failing)
    assert code == 3 and out["details"]["reason"] == "uninstall_incomplete"
    assert out["details"]["step"] == "codex" and (shims / "tsw.cmd").is_file()
    code, out, text = run_setup(product, "uninstall", "--yes", env=env)
    assert code == 0, text
    assert codex_calls(fake)[-2:] == [
        "plugin remove task-steward@task-steward-local --json",
        "plugin marketplace remove task-steward-local --json",
    ]
    removed = out["removed"]["codex"]
    assert removed["ok"] is True and removed["backups"]
    assert "没有恢复" in removed["note"]
    text_now = config(env).read_bytes().decode("utf-8")
    assert text_now.startswith(WITHOUT_POC) and "[mcp_servers.tsw" not in text_now
    assert "task-steward-local" not in text_now
    assert "Codex app" in out["note"] and not shims.exists()


@pytest.mark.use_case(UC)
def test_a_marketplace_registered_elsewhere_is_replaced_and_reported(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    # Another data directory's marketplace of the same name, registered earlier.
    other = tmp_path / "other-data"
    for relative, data in codex_host.plugin_files().items():
        target = other / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    command = [str(fake.bin / "codex.cmd"), "plugin", "marketplace", "add"]
    subprocess.run(
        [*command, str(other / "codex" / "marketplace")], env=env, check=True, capture_output=True
    )
    home = tmp_path / "data"
    answers = codex_answers(tmp_path, home)
    code, planned, text = run_setup(product, "plan", "--answers", str(answers), env=env)
    assert code == 0, text
    step = {s["step"]: s for s in planned["steps"]}["codex"]
    assert step["actions"][0].startswith("codex plugin marketplace remove task-steward-local")
    assert str(other) in step["actions"][0]
    assert install(product, answers, env)[0] == 0
    assert record(env)["steps"]["codex"]["marketplace_before"] == str(
        (other / "codex" / "marketplace").resolve()
    )
    code, out, text = run_setup(product, "uninstall", "--yes", env=env)
    assert code == 0, text
    assert "没有恢复" in out["removed"]["codex"]["marketplace"]


@pytest.mark.use_case(UC)
def test_codex_missing_or_logged_out_blocks_the_install(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    answers = codex_answers(tmp_path, tmp_path / "data")
    code, out, _ = run_setup(
        product, "plan", "--answers", str(answers), env={**env, "FAKE_CODEX_LOGIN": "out"}
    )
    assert any(p.startswith("codex：Codex 没有登录") for p in out["problems"])
    code, out, _ = install(product, answers, {**env, "FAKE_CODEX_LOGIN": "out"})
    assert code != 0 and out["details"]["reason"] == "setup_preconditions"
    assert not (Path(env["TSW_STATE_DIR"]) / "install.json").exists()
    # No codex command anywhere on PATH (the stand-ins, and any real one, left out).
    names = ("codex.cmd", "codex.exe", "codex")
    kept = [
        p for p in env["PATH"].split(os.pathsep) if not any((Path(p) / n).is_file() for n in names)
    ]
    code, out, _ = run_setup(
        product, "check", "--answers", str(answers), env={**env, "PATH": os.pathsep.join(kept)}
    )
    assert any(p.startswith("codex：找不到") for p in out["problems"])


@pytest.mark.use_case(UC)
def test_update_plugin_follows_the_render_only_from_the_registered_data_directory(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    home = tmp_path / "data"
    assert install(product, codex_answers(tmp_path, home), env)[0] == 0
    adds = sum("plugin add" in c for c in codex_calls(fake))
    report = codex_host.update_plugin(open_home(home), env)
    assert report["update"]["ran"] is True and report["update"]["returncode"] == 0
    assert sum("plugin add" in c for c in codex_calls(fake)) == adds + 1
    # Another data directory rendered with the same plugin: Codex has this one's marketplace,
    # so a render there does not refresh the plugin from here.
    other, _ = init_home(tmp_path / "other-data")
    codex_host.render_instructions(other)
    report = codex_host.update_plugin(other, env)
    assert report["update"]["ran"] is False and str(home) in report["update"]["reason"]
    assert "tsw setup install" in report["note"]
    assert sum("plugin add" in c for c in codex_calls(fake)) == adds + 1


SECRET = "sekrit-token-0123456789"


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    "written",
    [
        f'mcp_servers.tsw.env.API_TOKEN = "{SECRET}"  # {SECRET}\n',
        f'[mcp_servers]\ntsw = {{ command = "x", env = {{ TOKEN = "{SECRET}" }} }}\n',
    ],
)
def test_a_tsw_entry_written_another_way_never_shows_its_values(
    tmp_path: Path, product: Path, env: dict[str, str], written: str
) -> None:
    """Review r11 F17: the plan, the errors, the checks and the record name the line and the
    key, never what is on the line."""
    config(env).write_text(written, encoding="utf-8")
    answers = codex_answers(tmp_path, tmp_path / "data")
    _, planned, plan_text = run_setup(product, "plan", "--answers", str(answers), env=env)
    step = {s["step"]: s for s in planned["steps"]}["codex"]
    assert "mcp_servers.tsw" in step["problem"] and "第 " in step["problem"]
    _, out, install_text = install(product, answers, env)
    assert checks(out)["codex_user_entry"]["ok"] is False
    _, _, verify_text = run_setup(product, "verify", env=env)
    saved = (Path(env["TSW_STATE_DIR"]) / "install.json").read_text(encoding="utf-8")
    for text in (plan_text, install_text, verify_text, saved):
        assert SECRET not in text
    assert config(env).read_text(encoding="utf-8").startswith(written)  # left alone


def existing_home(root: Path, layer: dict[str, Any]) -> None:
    init_home(root)
    target = root / "config" / "task-steward.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, **layer}), encoding="utf-8")


@pytest.mark.use_case(UC)
def test_setup_does_not_switch_an_existing_claude_data_directory_to_codex(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    """Review r11 F18: the chosen host must be the one the data directory is configured for."""
    home = tmp_path / "data"
    existing_home(home, {})
    before = sorted(p.relative_to(home).as_posix() for p in home.rglob("*"))
    answers = codex_answers(tmp_path, home)
    code, planned, _ = run_setup(product, "plan", "--answers", str(answers), env=env)
    problem = next(p for p in planned["problems"] if "不迁移" in p)
    assert "plugins.host_integration" in problem and "tsw host render" in problem
    assert "新的数据目录" in problem
    code, out, _ = install(product, answers, env)
    assert code != 0 and out["details"]["reason"] == "setup_preconditions"
    assert codex_calls(fake) == [] and not (Path(env["TSW_STATE_DIR"]) / "install.json").exists()
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == before


@pytest.mark.use_case(UC)
def test_setup_does_not_switch_an_existing_codex_data_directory_to_claude(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    home = tmp_path / "data"
    existing_home(home, CODEX_CONFIG)
    answers = write_answers(tmp_path, home)  # host: claude-code
    _, planned, _ = run_setup(product, "plan", "--answers", str(answers), env=env)
    assert any("主宿主是 codex" in p and "不迁移" in p for p in planned["problems"])
    assert planned["ok"] is False


@pytest.mark.use_case(UC)
def test_verify_checks_the_configured_host(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    home = tmp_path / "data"
    assert install(product, codex_answers(tmp_path, home), env)[0] == 0
    target = home / "config" / "task-steward.json"
    layer = json.loads(target.read_text(encoding="utf-8"))
    layer["plugins"]["host_integration"] = "claude-code"
    target.write_text(json.dumps(layer), encoding="utf-8")
    code, out, _ = run_setup(product, "verify", env=env)
    found = {c["check"]: c for c in out["checks"]}
    assert code == 3 and found["config_host"]["ok"] is False
    assert found["config_host"]["detail"] == {"configured": "claude-code", "installed": "codex"}


@pytest.mark.use_case(UC)
def test_uninstall_keeps_a_plugin_that_no_longer_comes_from_this_data_directory(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    """Review r11 F19: only our plugin is removed; without the list nothing is."""
    assert install(product, codex_answers(tmp_path, tmp_path / "data"), env)[0] == 0
    shims = Path(env["TSW_STATE_DIR"]) / "bin"
    # Codex's list cannot be read: the uninstall stops before removing anything.
    failing = {**env, "FAKE_CODEX_PLUGIN_FAIL": "plugin list"}
    code, out, _ = run_setup(product, "uninstall", "--yes", env=failing)
    assert code == 3 and out["details"]["reason"] == "uninstall_incomplete"
    assert "读不到" in out["details"]["removed"]["codex"]["problem"]
    assert not any("remove" in c for c in codex_calls(fake)) and (shims / "tsw.cmd").is_file()
    # The plugin now comes from somewhere else: kept and reported.
    state = Path(env["CODEX_HOME"]) / "fake-plugins.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    elsewhere = str(tmp_path / "elsewhere" / "plugins" / "task-steward")
    data["installed"]["task-steward@task-steward-local"]["path"] = elsewhere
    state.write_text(json.dumps(data), encoding="utf-8")
    code, out, text = run_setup(product, "uninstall", "--yes", env=env)
    assert code == 0, text
    removed = out["removed"]["codex"]
    assert "plugin remove" not in " ".join(codex_calls(fake))
    assert elsewhere in removed["plugin"] and "保留" in removed["plugin"]
    assert removed["removed"] == ["marketplace task-steward-local"]


@pytest.mark.use_case(UC)
def test_a_failed_app_server_query_fails_verify_after_reload(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    """Review r11 F20: once installed, an unverified tsw server or hooks trust is a failure."""
    assert install(product, codex_answers(tmp_path, tmp_path / "data"), env)[0] == 0
    broken = {**env, "FAKE_CODEX_FAIL": "hooks/list"}
    _, out, _ = run_setup(product, "verify", env=broken)
    found = {c["check"]: c for c in out["checks"]}
    assert found["codex_hooks"]["ok"] is None and "error" in found["codex_hooks"]["detail"]
    _, out, _ = run_setup(product, "verify", "--after-reload", env=broken)
    found = {c["check"]: c for c in out["checks"]}
    assert found["codex_mcp"]["ok"] is False and found["codex_hooks"]["ok"] is False
    assert {"codex_mcp", "codex_hooks"} <= set(out["failed"])
    trusted = {**env, "FAKE_CODEX_HOOKS_TRUST": "trusted"}
    _, out, _ = run_setup(product, "verify", "--after-reload", env=trusted)
    found = {c["check"]: c for c in out["checks"]}
    assert found["codex_mcp"]["ok"] is True and found["codex_hooks"]["ok"] is True
    assert not [name for name in out["failed"] if name.startswith("codex")]


@pytest.mark.use_case(UC)
def test_update_plugin_does_not_run_when_the_marketplace_source_cannot_be_read(
    tmp_path: Path, product: Path, fake: FakeCodex, env: dict[str, str]
) -> None:
    """PR review thread 1: an unread or missing registration is not taken for ours."""
    home = tmp_path / "data"
    assert install(product, codex_answers(tmp_path, home), env)[0] == 0
    adds = sum("plugin add" in c for c in codex_calls(fake))
    failing = {**env, "FAKE_CODEX_PLUGIN_FAIL": "marketplace list"}
    report = codex_host.update_plugin(open_home(home), failing)
    assert report["update"]["ran"] is False and report["update"]["verified"] is False
    assert "读不到" in report["update"]["reason"]
    command = [str(fake.bin / "codex.cmd"), "plugin", "marketplace", "remove"]
    subprocess.run([*command, "task-steward-local"], env=env, check=True, capture_output=True)
    report = codex_host.update_plugin(open_home(home), env)
    assert report["update"]["ran"] is False and "没有登记" in report["update"]["reason"]
    assert sum("plugin add" in c for c in codex_calls(fake)) == adds


@pytest.mark.use_case(UC)
def test_the_entry_checks_the_chosen_hosts_command_line_only_after_the_question(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    """PR review thread 6: a machine with Codex and no Claude Code is not stopped before the
    host question; the plan then checks the chosen host's command line."""
    names = ("claude.cmd", "claude.exe", "claude")
    kept = [
        p for p in env["PATH"].split(os.pathsep) if not any((Path(p) / n).is_file() for n in names)
    ]
    bare = {**env, "PATH": os.pathsep.join(kept)}
    _, checked, _ = run_setup(product, "check", env=bare)
    assert not [p for p in checked["problems"] if p.startswith(("claude：", "codex："))]
    codex = codex_answers(tmp_path, tmp_path / "data")
    _, planned, _ = run_setup(product, "plan", "--answers", str(codex), env=bare)
    assert not [p for p in planned["problems"] if p.startswith("claude：")] and planned["ok"]
    claude = write_answers(tmp_path, tmp_path / "data")  # host: claude-code
    _, planned, _ = run_setup(product, "plan", "--answers", str(claude), env=bare)
    assert any(p.startswith("claude：找不到") for p in planned["problems"])
    # The interactive entry's machine check before the questions blocks on neither.
    from tsw.setup import interactive  # noqa: PLC0415

    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(bare)
        args = argparse.Namespace(python=None, claude=None)
        _, blocking = interactive._machine(args)  # pyright: ignore[reportPrivateUsage]
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert not [p for p in blocking if p.startswith(("claude：", "codex："))]


@pytest.mark.use_case(UC)
def test_teams_chat_is_refused_for_a_codex_data_directory(
    tmp_path: Path, product: Path, env: dict[str, str]
) -> None:
    """PR review thread 7: no routine session on Codex, so no Teams self-chat."""
    answers = write_answers(tmp_path, tmp_path / "data", host="codex", human_channels="teams-chat")
    _, planned, _ = run_setup(product, "plan", "--answers", str(answers), env=env)
    assert any("teams-chat" in p and "in-session" in p for p in planned["problems"])
    code, out, _ = install(product, answers, env)
    assert code != 0 and out["details"]["reason"] == "setup_preconditions"
