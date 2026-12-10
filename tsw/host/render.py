"""Named slots in the instructions' sources (DN049 §3.5): one source, each host's own words.

The worker instructions (``plugin/roles/worker.md``) and the main session's skills
(``tsw/host/*_skill.md``) are shared by every host. The few paragraphs that depend on the host
(creating sessions, messaging, the question box at the end of a turn, timers, links) are
wrapped in a slot::

    <!-- slot: worker-ask-user -->
    …the reference host's text (Claude Code)…
    <!-- /slot -->

Each marker is a line of its own. :func:`slotted` renders a source for a host: without slot
texts (the reference host, ``HostIntegration.text_slots()`` returning None) it drops the marker
lines and keeps the text between them, so Claude Code's output is the source without the
markers, byte for byte; with slot texts every slot's content is replaced by the host's text for
it, and a slot the host gives no text for refuses the render, naming the slots that are missing,
so the reference host's words never leak into another host's instructions.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from tsw.errors import rejected

_OPEN = re.compile(r"^<!-- slot: ([a-z0-9][a-z0-9-]*) -->$")
_CLOSE = "<!-- /slot -->"


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _marker(line: str) -> str:
    return line.rstrip("\r\n")


def slot_names(text: str) -> list[str]:
    """The slots of a source, in order."""
    return [m.group(1) for line in _lines(text) if (m := _OPEN.match(_marker(line)))]


def slotted(text: str, slots: Mapping[str, str] | None, *, source: str = "") -> str:
    """``text`` rendered for a host: see the module's description.

    A slot text replaces everything between the markers; it gets a final line break when the
    replaced content ended with one and the text has none.
    """
    out: list[str] = []
    missing: list[str] = []
    current: str | None = None
    kept: list[str] = []
    for number, line in enumerate(_lines(text), start=1):
        bare = _marker(line)
        opened = _OPEN.match(bare)
        if opened:
            if current is not None:
                raise rejected(
                    f"{source} 第 {number} 行：槽位 {opened.group(1)} 嵌套在 {current} 中",
                    reason="slot_nested",
                    source=source,
                )
            current, kept = opened.group(1), []
            continue
        if bare == _CLOSE:
            if current is None:
                raise rejected(
                    f"{source} 第 {number} 行：多余的槽位结束标记",
                    reason="slot_unbalanced",
                    source=source,
                )
            if slots is None:
                out.extend(kept)
            elif current in slots:
                given = slots[current]
                ended = bool(kept) and kept[-1].endswith("\n")
                out.append(given + ("\n" if ended and given and not given.endswith("\n") else ""))
            else:
                missing.append(current)
            current = None
            continue
        if current is None:
            out.append(line)
        else:
            kept.append(line)
    if current is not None:
        raise rejected(
            f"{source}：槽位 {current} 没有结束标记", reason="slot_unbalanced", source=source
        )
    if missing:
        raise rejected(
            f"宿主没有为 {source} 的槽位给出文字：{', '.join(missing)}",
            reason="slot_missing",
            source=source,
            missing=missing,
        )
    return "".join(out)


def missing_slots(sources: Iterable[str], slots: Mapping[str, str]) -> list[str]:
    """Slots of ``sources`` that ``slots`` has no text for (sorted, each once)."""
    found = {name for text in sources for name in slot_names(text)}
    return sorted(found - set(slots))


def render_file(source: Path, slots: Mapping[str, str] | None) -> bytes:
    """A source file rendered for a host (the bytes a host's render writes)."""
    return slotted(source.read_bytes().decode("utf-8"), slots, source=source.name).encode("utf-8")


def remove_obsolete_skill(skills_root: Path, name: str) -> bool:
    """Remove a legacy tsw-managed skill directory (``<skills_root>/<name>/SKILL.md``).

    Only the ``SKILL.md`` file tsw wrote is unlinked, and the directory itself is removed only
    when empty, so any unknown files inside it stay intact. Symlinks and junctions on the way
    are never followed. Returns whether the legacy file or directory was removed.
    """
    if skills_root.is_symlink() or not skills_root.is_dir():
        return False
    legacy = skills_root / name
    if legacy.is_symlink() or not legacy.is_dir():
        return False
    resolved_root = skills_root.resolve()
    resolved_legacy = legacy.resolve()
    if resolved_legacy != resolved_root / name:
        return False
    removed = False
    skill = legacy / "SKILL.md"
    if (
        not skill.is_symlink()
        and skill.is_file()
        and skill.resolve() == resolved_legacy / "SKILL.md"
    ):
        skill.unlink()
        removed = True
    with contextlib.suppress(OSError):
        legacy.rmdir()  # only when empty: any unknown files in the directory stay
        removed = True
    return removed
