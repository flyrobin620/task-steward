"""The Copilot app's text for the named slots of the shared instructions (DN049 §3.5, CP006 §3).

The texts are in ``slots.md`` next to this module, one block per slot, marked like the sources'
slots (``<!-- slot: <name> -->`` … ``<!-- /slot -->``). Every slot of ``plugin/roles/worker.md``
and ``tsw/host/*_skill.md`` has a block: a slot without one makes the render refuse
(:func:`tsw.host.render.slotted`), so Claude Code's words never reach a Copilot session.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

TEXTS = Path(__file__).with_name("slots.md")
_OPEN = re.compile(r"^<!-- slot: ([a-z0-9][a-z0-9-]*) -->$")
_CLOSE = "<!-- /slot -->"


def parse(text: str) -> dict[str, str]:
    """The blocks of a slot-text file: name → text (with its final line break)."""
    found: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        opened = _OPEN.match(bare)
        if opened:
            if current is not None:
                raise ValueError(f"slots.md：槽位 {opened.group(1)} 嵌套在 {current} 中")
            current, lines = opened.group(1), []
        elif bare == _CLOSE:
            if current is None:
                raise ValueError("slots.md：多余的槽位结束标记")
            if current in found:
                raise ValueError(f"slots.md：槽位 {current} 重复")
            found[current] = "".join(lines)
            current = None
        elif current is not None:
            lines.append(line)
    if current is not None:
        raise ValueError(f"slots.md：槽位 {current} 没有结束标记")
    return found


@lru_cache(maxsize=1)
def _cached(stamp: float) -> dict[str, str]:
    del stamp
    return parse(TEXTS.read_text(encoding="utf-8"))


def texts() -> dict[str, str]:
    """Every slot's Copilot text."""
    return dict(_cached(TEXTS.stat().st_mtime))
