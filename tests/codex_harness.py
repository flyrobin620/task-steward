"""A data directory whose main host is Codex, and a stand-in ``codex`` command (CX006).

The stand-in is ``tests/fixtures/fake_codex.py`` behind a ``codex.cmd`` put first on ``PATH``:
it answers ``codex app-server`` (threads kept in a state file, as Codex keeps them),
``codex exec resume`` and ``codex queue`` the way codex-cli 0.163.0 did in the T369 and T371
measurements, and logs every call. No model is called.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from tests.machine_harness import Harness
from tests.support import REPO_ROOT
from tsw.home import Home
from tsw.roles import render_roles

FAKE_CODEX = REPO_ROOT / "tests" / "fixtures" / "fake_codex.py"
CODEX_CONFIG: dict[str, Any] = {
    "plugins": {"host_integration": "codex"},
    "roles": {
        "orchestrator": {"session": "codex-app-server", "model": "gpt-6-astra"},
        "worker": {"session": "codex-app-server", "model": "gpt-6-astra", "effort": "low"},
        "reviewer": {"session": "copilot-cli", "fallback_session": None, "model": "grok-4.7"},
    },
    "routine": {"enabled": False},
}


class FakeCodex:
    """Where the stand-in logs and keeps its threads."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.bin = folder / "bin"
        self.bin.mkdir(exist_ok=True)
        (self.bin / "codex.cmd").write_text(
            f'@"{sys.executable}" "{FAKE_CODEX}" %*\r\n', encoding="utf-8"
        )
        self.log = folder / "codex.log"
        self.state = folder / "codex-state.json"

    def env(self) -> dict[str, str]:
        return {
            "FAKE_CODEX_LOG": str(self.log),
            "FAKE_CODEX_STATE": str(self.state),
            "FAKE_CODEX_ANSWERS": str(self.log.with_name("answers.json")),
        }

    def path(self, current: str) -> str:
        return os.pathsep.join([str(self.bin), current])

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def requests(self, method: str) -> list[dict[str, Any]]:
        return [c.get("params") or {} for c in self.calls() if c.get("method") == method]

    def execs(self) -> list[dict[str, Any]]:
        return [c for c in self.calls() if c.get("argv", [None])[0] == "exec"]

    def queued(self) -> list[dict[str, Any]]:
        return [c for c in self.calls() if c.get("argv", [None])[0] == "queue"]

    def threads(self) -> dict[str, Any]:
        if not self.state.is_file():
            return {}
        return dict(json.loads(self.state.read_text(encoding="utf-8")).get("threads") or {})


# The harness's review rounds (Harness.complete) use the codex-app-server reviewer.
CODEX_REVIEWED: dict[str, Any] = {
    "roles": {
        **CODEX_CONFIG["roles"],
        "reviewer": {"session": "codex-app-server", "model": "gpt-6-astra"},
    }
}


def codex_harness(home: Home, **extra: Any) -> Harness:
    """A harness over ``home`` configured for Codex, with the Codex worker instructions."""
    render_roles(home.root, "codex")
    return Harness(home, {**CODEX_CONFIG, **extra})


def wait_done(home: Home, *, count: int = 1, timeout: float = 30) -> None:
    """Wait until ``count`` turns tsw started have ended (their ``.done`` files)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(list((home.root / "cache" / "codex-turns").rglob("*.done"))) >= count:
            return
        time.sleep(0.1)
    raise AssertionError("the Codex turn did not end in time")
