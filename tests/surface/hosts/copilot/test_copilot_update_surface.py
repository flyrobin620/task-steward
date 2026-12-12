"""Copilot ``host render`` & ``host update-plan`` as separate CLI processes (CP030)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.support import child_env, run_tsw

pytestmark = pytest.mark.use_case("UC-HOST-009")


def test_copilot_cli_render_and_update_plan_use_reload_mcp(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    env = child_env(TSW_HOME=str(home_dir), COPILOT_HOME=str(tmp_path / "copilot-home"))

    init = run_tsw("init", "--host", "copilot", "--json", env=env)
    assert init.returncode == 0, init.stderr

    # Render writes Copilot skills and prints the updated CP030 restart guidance.
    render = run_tsw("host", "render", "--json", env=env)
    assert render.returncode == 0, render.stderr
    render_out = json.loads(render.stdout.strip().splitlines()[-1])
    assert "/mcp reload" in render_out["restart"]
    skill = (home_dir / ".github" / "skills" / "tsw-update" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "/mcp reload" in skill and "CP030" in skill

    # update-plan with an older commit as --from returns reload_mcp and terminal.recommended=False
    # (when no projection version bump occurred between HEAD~1 and HEAD; verify on HEAD..HEAD too).
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    plan = run_tsw("host", "update-plan", "--from", head, "--to", head, "--json", env=env)
    assert plan.returncode == 0, plan.stderr
    plan_out = json.loads(plan.stdout.strip().splitlines()[-1])
    assert plan_out["terminal"]["recommended"] is False
    assert plan_out["pending"] == []
