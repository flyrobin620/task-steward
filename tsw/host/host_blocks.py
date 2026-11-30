"""Host blocks in the instruction sources (CX006 §3.2): one source, a few host-specific passages.

A skill source, the worker instructions and the data directory's ``CLAUDE.md`` / ``AGENTS.md``
template are written once for every host. The few passages that depend on the host (creating a
session, sending another session a message, the end-of-turn question box, timers) are host
blocks::

    <!-- host: claude-code -->
    ... what a Claude Code session does ...
    <!-- host: codex -->
    ... what a Codex thread does ...
    <!-- /host -->

:func:`expand` keeps the current host's part of every block and drops the markers and the other
hosts' parts; text outside blocks is kept as it is. A marker alone on its line goes with its line
ending, so a source whose blocks only add another host's passages expands, for Claude Code, to
exactly the text it had before blocks existed (a unit test locks the bytes). A block may name a
host only once and need not name every host: a host it does not name gets nothing from it.
"""

from __future__ import annotations

import re

from tsw.errors import rejected

HOSTS = ("claude-code", "codex")
_MARKER = re.compile(r"<!-- host: ([a-z][a-z-]*) -->|<!-- /host -->")


def _whole_line(text: str, start: int, end: int) -> bool:
    """Whether the marker at ``text[start:end]`` is alone on its line."""
    before = start == 0 or text[start - 1] == "\n"
    after = end == len(text) or text[end] == "\n" or text.startswith("\r\n", end)
    return before and after


def expand(text: str, host: str) -> str:
    """``text`` for ``host``: each block's part for that host, nothing of the other hosts'."""
    if host not in HOSTS:
        raise rejected(f"未知的宿主 {host}", reason="invalid_input", host=host)
    out: list[str] = []
    pos = 0
    current: str | None = None  # the host of the part being read, inside a block
    named: set[str] = set()
    for found in _MARKER.finditer(text):
        start, end = found.start(), found.end()
        if _whole_line(text, start, end):
            if text.startswith("\r\n", end):
                end += 2
            elif end < len(text):
                end += 1
        if current is None or current == host:
            out.append(text[pos:start])
        name = found.group(1)
        if name is None:  # the end of a block
            if current is None:
                raise rejected("宿主块的结束标记前没有开始标记", reason="host_block_invalid")
            current, named = None, set()
        else:
            if name not in HOSTS:
                raise rejected(f"宿主块中有未知的宿主 {name}", reason="host_block_invalid")
            if name in named:
                raise rejected(f"同一宿主块中 {name} 出现了两次", reason="host_block_invalid")
            named.add(name)
            current = name
        pos = end
    if current is not None:
        raise rejected("宿主块没有结束标记 <!-- /host -->", reason="host_block_invalid")
    out.append(text[pos:])
    return "".join(out)


def expand_bytes(data: bytes, host: str) -> bytes:
    """:func:`expand` on UTF-8 bytes (the sources are written to the data directory as bytes)."""
    return expand(data.decode("utf-8"), host).encode("utf-8")
