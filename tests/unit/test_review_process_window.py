"""The reviewer's ``codex app-server`` opens no console window of its own (Windows, T371)."""

from __future__ import annotations

import io
import sys
from typing import Any

import pytest

from tsw.review import codex
from tsw.review.process import NO_WINDOW

pytestmark = pytest.mark.use_case("UC-REVIEW-002")


def test_the_reviewer_app_server_asks_for_no_console_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A console program started from a process without a console (the tsw MCP server under a
    desktop app) otherwise gets a window of its own that flashes on the screen."""
    if sys.platform == "win32":
        assert NO_WINDOW == 0x08000000
    else:
        assert NO_WINDOW == 0
    seen: dict[str, Any] = {}

    class Proc:
        stdout = io.StringIO("")
        stdin = io.StringIO()

    class Tree:
        def __init__(self, argv: list[str], **popen: Any) -> None:
            seen["argv"] = argv
            seen.update(popen)
            self.proc = Proc()

    monkeypatch.setattr(codex, "ProcessTree", Tree)
    codex.AppServer("codex")
    assert seen["argv"] == ["codex", "app-server"]
    assert seen["creationflags"] == NO_WINDOW
