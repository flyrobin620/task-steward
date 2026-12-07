"""The terminal entry ``setup.ps1`` on a machine without Claude Code (T422, F-T406-7): it does not
stop at the probe but hands the host to ``tsw setup``, which picks from the hosts this machine has
(DN009 §6, CC009 §8).

PowerShell, Python, git and the files are real; the GitHub Copilot app is an empty
``github.exe`` where the app installs (simulated), Claude Code is on neither ``PATH`` nor in
``LOCALAPPDATA``, and the user ``Path`` and Task Scheduler are the usual stand-ins.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from tests.setup_harness import claude_calls, make_product, record, setup_env
from tests.surface.hosts.claude_code.test_setup_surface import bare_path, powershell

pytestmark = [
    pytest.mark.use_case("UC-SETUP-001"),
    pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell"),
]


def no_claude_env(tmp_path: Path, *, copilot: bool) -> dict[str, str]:
    """Python and git on ``PATH`` and nothing else of the user's; the Copilot app where it
    installs when asked for."""
    env = setup_env(tmp_path)
    git = shutil.which("git")
    assert git is not None
    env["PATH"] = os.pathsep.join(
        [str(Path(sys.executable).parent), str(Path(git).parent), bare_path()]
    )
    env["COPILOT_HOME"] = str(tmp_path / "copilot-home")
    if copilot:
        app = Path(env["LOCALAPPDATA"]) / "Programs" / "GitHub Copilot" / "github.exe"
        app.parent.mkdir(parents=True, exist_ok=True)
        app.write_bytes(b"")
    return env


def test_setup_ps1_without_claude_code_installs_for_the_copilot_app(tmp_path: Path) -> None:
    product = make_product(tmp_path)
    env = no_claude_env(tmp_path, copilot=True)
    home = tmp_path / "data"
    # language, reviewer, channels, no Dashboard service, its port, user settings; confirm.
    replies = [str(home), "", "", "", "否", "", "", "是"]
    proc = powershell(product / "setup.ps1", "-NoBrowser", env=env, stdin="\n".join(replies) + "\n")
    text = proc.stdout + proc.stderr
    assert proc.returncode == 0, text
    # The probe's note is shown, and the install goes on with the one host this machine has.
    assert "找不到 Claude Code" in text
    assert "宿主：copilot" in text
    config = json.loads((home / "config" / "task-steward.json").read_text(encoding="utf-8"))
    assert config["plugins"]["host_integration"] == "copilot"
    assert record(env)["status"] == "installed"
    assert claude_calls(tmp_path) == []


def test_setup_ps1_without_any_host_app_stops_in_tsw_setup(tmp_path: Path) -> None:
    product = make_product(tmp_path)
    env = no_claude_env(tmp_path, copilot=False)
    home = tmp_path / "data"
    replies = [str(home)] + [""] * 8
    proc = powershell(product / "setup.ps1", "-NoBrowser", env=env, stdin="\n".join(replies) + "\n")
    text = proc.stdout + proc.stderr
    assert proc.returncode != 0, text
    # tsw setup, not the probe, stops: it says how it looks for each host's app.
    assert "本机找不到任何宿主的 app" in text
    assert not home.exists()
