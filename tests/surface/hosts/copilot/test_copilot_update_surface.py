"""Copilot ``host render`` & ``host update-plan`` as separate CLI processes (CP030)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.setup_harness import git, make_product
from tests.support import child_env, slack

pytestmark = pytest.mark.use_case("UC-HOST-009")


def _run_product_tsw(product: Path, *args: str, env: dict[str, str]) -> dict[str, Any]:
    launcher = product / "plugin" / "bin" / "tsw_launch.py"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(launcher), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_copilot_cli_render_and_update_plan_use_reload_mcp(tmp_path: Path) -> None:
    product = make_product(tmp_path)
    base = git(product, "rev-parse", "HEAD")

    home_dir = tmp_path / "home"
    env = child_env(
        TSW_HOME=str(home_dir),
        TSW_REPO=str(product),
        COPILOT_HOME=str(tmp_path / "copilot-home"),
    )

    _run_product_tsw(product, "init", "--host", "copilot", "--json", env=env)
    render_out = _run_product_tsw(product, "host", "render", "--json", env=env)
    assert "/mcp reload" in str(render_out["restart"])
    skill = (home_dir / ".github" / "skills" / "tsw-update" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "/mcp reload" in skill and "CP030" in skill

    # Commit a runtime + hooks wiring + AGENTS.md change in the isolated product checkout.
    ledger_py = product / "tsw" / "ledger.py"
    ledger_py.write_text(ledger_py.read_text(encoding="utf-8") + "\n# touch\n", encoding="utf-8")
    install_py = product / "tsw" / "hosts" / "copilot" / "install.py"
    install_py.write_text(install_py.read_text(encoding="utf-8") + "\n# hook\n", encoding="utf-8")
    integ_py = product / "tsw" / "hosts" / "copilot" / "integration.py"
    integ_py.write_text(
        integ_py.read_text(encoding="utf-8").replace(
            "# TaskSteward 数据目录", "# TaskSteward 数据目录（更新）", 1
        ),
        encoding="utf-8",
    )
    git(product, "commit", "-q", "-am", "copilot runtime, hooks and instructions change")
    head = git(product, "rev-parse", "HEAD")

    plan_out = _run_product_tsw(
        product, "host", "update-plan", "--from", base, "--to", head, "--json", env=env
    )
    assert plan_out["terminal"]["recommended"] is False
    actions = {a["action"]: a for a in plan_out["actions"]}
    assert actions["reload"]["mode"] == "reload_mcp"
    assert actions["reload"]["hooks_changed"] is True
    assert actions["instructions"]["mode"] == "compact"
