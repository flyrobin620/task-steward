"""``tsw host update`` as the user runs it: a separate process in a terminal (DN031, T367).

A product checkout copied from this repository is installed by ``tsw setup`` (Claude Code's plugin
commands, the user ``Path`` and Task Scheduler are stand-ins, as in the install tests); a new
commit is pushed to its ``origin``, whose CI the ``gh`` stand-in reports (simulated). The pull,
the run of the pulled version, the rerun install, the render, the user settings and the ledger
are real.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_terminal_update import FakeGh
from tests.setup_harness import (
    fake_claude,
    fake_workdeck,
    git,
    make_product,
    run_setup,
    settings,
    setup_env,
    workdeck_calls,
    write_answers,
)
from tests.support import child_env, slack
from tsw.host import update_plan as up
from tsw.hosts.claude_code.integration import AUTO_MODE_RULES

UC = "UC-HOST-010"
SLUG = "https://github.com/acme/task-steward.git"


def _tsw(
    product: Path, *args: str, env: dict[str, str], cwd: Path
) -> tuple[int, list[dict[str, Any]], str]:
    launcher = product / "plugin" / "bin" / "tsw_launch.py"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(launcher), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        timeout=slack(600),
        check=False,
    )
    found = [
        json.loads(line)
        for line in (proc.stdout + "\n" + proc.stderr).splitlines()
        if line.startswith("{")
    ]
    return proc.returncode, found, proc.stdout + proc.stderr


@pytest.fixture
def installed(tmp_path: Path) -> tuple[Path, Path, dict[str, str], str]:
    """A product installed by ``tsw setup``, its ``origin`` one commit ahead (install script and
    a skill changed). Returns the product, the data directory, the environment and the target."""
    product, claude = make_product(tmp_path), fake_claude(tmp_path)
    home = tmp_path / "data"
    env = setup_env(tmp_path)
    code, out, text = run_setup(
        product,
        "install",
        "--answers",
        str(write_answers(tmp_path, home)),
        "--claude",
        str(claude),
        "--no-browser",
        env=env,
    )
    assert code == 0 and out, text
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(product), str(bare)], check=True)
    git(product, "remote", "add", "origin", SLUG)
    git(product, "config", f"url.{bare.as_posix()}.insteadOf", SLUG)
    git(product, "fetch", "-q", "origin")
    upstream = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", str(bare), str(upstream)], check=True)
    (upstream / "setup.ps1").write_text(
        (upstream / "setup.ps1").read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8"
    )
    skill = upstream / "tsw" / "host" / "orchestrate_skill.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    git(upstream, "commit", "-q", "-am", "T902 change")
    git(upstream, "push", "-q", "origin", "main")
    return product, home, env, git(upstream, "rev-parse", "HEAD")


@pytest.mark.use_case(UC)
def test_one_command_pulls_and_brings_the_install_up_to_date(
    installed: tuple[Path, Path, dict[str, str], str], tmp_path: Path
) -> None:
    product, home, env, target = installed
    before = git(product, "rev-parse", "HEAD")
    gh = FakeGh(tmp_path, env)
    # An older text of one rule: the install script maintains the user settings here.
    path = Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json"
    data = settings(env)
    allow = data["autoMode"]["allow"]
    allow[0] = allow[0].split(":")[0] + ": old text"
    path.write_text(json.dumps(data), encoding="utf-8")
    # CI not passed yet: nothing changes.
    gh.set({target: [{"name": "CI", "status": "in_progress", "conclusion": "", "url": "u"}]})
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update", "--json", env=env, cwd=tmp_path
    )
    assert code != 0 and found[-1]["details"]["reason"] == "ci_not_passed", text
    assert git(product, "rev-parse", "HEAD") == before
    gh.set({target: [{"name": "CI", "status": "completed", "conclusion": "success", "url": "u"}]})
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update", "--json", env=env, cwd=tmp_path
    )
    assert code == 0, text
    result = found[-1]
    assert git(product, "rev-parse", "HEAD") == target
    # The pulled version ran the rest: rerun install (it also put the rule back), render.
    assert result["pulled"]["from"] == before and result["to"] == target
    assert result["actions"][:2] == ["reinstall", "host_rules"]
    assert up.missing_rules(settings(env)["autoMode"]["allow"], AUTO_MODE_RULES) == []
    marker = json.loads((home / "tsw-home.json").read_text(encoding="utf-8"))
    assert marker["rendered"]["commit"] == target
    assert marker["updated"]["to"] == target and marker["updated"]["via"] == "terminal"
    assert result["user_steps"][-1].startswith("在主会话中说一句")
    # The ledger record, read the way the main session's update-plan reports it.
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update-plan", "--json", env=env, cwd=tmp_path
    )
    assert code == 0, text
    assert found[-1]["state"]["last_update"]["sequence"] == result["sequence"]


@pytest.mark.use_case(UC)
def test_no_host_session_may_run_it(tmp_path: Path) -> None:
    env = child_env(CLAUDE_CODE_HOST_SESSION_ID="local_x")
    proc = subprocess.run(
        [sys.executable, "-m", "tsw", "host", "update", "--no-pull", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(tmp_path),
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode != 0
    error = json.loads(proc.stderr.strip().splitlines()[-1])
    assert error["details"]["reason"] == "host_session_cli"
    assert "终端" in error["message"]


def _answers_file(env: dict[str, str]) -> Path:
    return Path(env["TSW_STATE_DIR"]) / "setup-answers.json"


def _passing(gh: FakeGh, target: str) -> None:
    gh.set({target: [{"name": "CI", "status": "completed", "conclusion": "success", "url": "u"}]})


def _old_rule(env: dict[str, str]) -> str:
    """One TaskSteward rule in the user settings set back to an older text."""
    path = Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json"
    data = settings(env)
    allow = data["autoMode"]["allow"]
    allow[0] = allow[0].split(":")[0] + ": old text"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path.read_text(encoding="utf-8")


@pytest.mark.use_case(UC)
def test_the_rerun_install_keeps_the_saved_choices_and_no_rules(
    installed: tuple[Path, Path, dict[str, str], str], tmp_path: Path
) -> None:
    """r2 F6: the saved answers are read as the installer reads them (an older file without the
    workdeck answer does not wire workdeck, an old reviewer is migrated); r1 F1: --no-rules
    leaves the user settings alone while the install reruns."""
    product, home, env, target = installed
    answers = json.loads(_answers_file(env).read_text(encoding="utf-8"))
    answers.pop("workdeck", None)
    answers["reviewer"] = "claude-subagent"
    _answers_file(env).write_text(json.dumps(answers), encoding="utf-8")
    fake_workdeck(tmp_path, env)
    before = _old_rule(env)
    _passing(FakeGh(tmp_path, env), target)
    code, found, text = _tsw(
        product,
        "--home",
        str(home),
        "host",
        "update",
        "--no-rules",
        "--json",
        env=env,
        cwd=tmp_path,
    )
    result = found[-1]
    assert code != 0 and "host_rules" in result["pending"], text  # left for the user: not ok
    assert "reinstall" in result["actions"] and "host_rules" not in result["actions"], text
    assert "failed" not in result, text
    assert (Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json").read_text("utf-8") == before
    assert not [c for c in workdeck_calls(tmp_path) if "plugin add" in c]
    assert any("--no-rules" in s for s in result["user_steps"])


@pytest.mark.use_case(UC)
def test_a_reinstall_that_did_not_finish_is_retried_by_the_next_update(
    installed: tuple[Path, Path, dict[str, str], str], tmp_path: Path
) -> None:
    """r1 F4, r2 F7: the failure stays recorded and pending after the render moved on, an
    install left ``installing`` is rerun, and a successful rerun clears it."""
    product, home, env, target = installed
    _passing(FakeGh(tmp_path, env), target)
    saved = _answers_file(env).read_text(encoding="utf-8")
    _answers_file(env).unlink()
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update", "--json", env=env, cwd=tmp_path
    )
    first = found[-1]
    assert first["failed"] == ["reinstall"] and first["verified"] is False, text
    assert git(product, "rev-parse", "HEAD") == target
    # As an install interrupted halfway leaves it; the answers are back.
    record_path = Path(env["TSW_STATE_DIR"]) / "install.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["status"] = "installing"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update-plan", "--json", env=env, cwd=tmp_path
    )
    assert code == 0 and "reinstall" in found[-1]["pending"], text  # not in the commits now
    _answers_file(env).write_text(saved, encoding="utf-8")
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update", "--no-pull", "--json", env=env, cwd=tmp_path
    )
    second = found[-1]
    assert "reinstall" in second["actions"] and "failed" not in second, text
    assert json.loads(record_path.read_text(encoding="utf-8"))["status"] == "installed"
    marker = json.loads((home / "tsw-home.json").read_text(encoding="utf-8"))
    assert marker["updated"]["failed"] == []
    code, found, text = _tsw(
        product, "--home", str(home), "host", "update-plan", "--json", env=env, cwd=tmp_path
    )
    assert code == 0 and "reinstall" not in found[-1]["pending"], text
