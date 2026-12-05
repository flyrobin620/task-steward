"""The Claude Code host renders and is told the same as before the host-neutral core (DN049 §4).

The fixtures in ``tests/fixtures/claude/golden/`` were written from ``main`` before T405 changed
the core; they must not change while the core is reworked (DN049 §4 item 1). See
``tests/claude_golden.py`` for what is collected.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests import claude_golden
from tsw.home import Home


def test_claude_outputs_are_byte_identical(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = claude_golden.collect(home, tmp_path, monkeypatch)
    if os.environ.get(claude_golden.WRITE_ENV) == "1":
        claude_golden.write(found)
    assert claude_golden.compare(found) == []
