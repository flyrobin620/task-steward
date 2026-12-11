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


def _is_link(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def _safe_obsolete_skill_dir(
    home_root: Path, skills_rel: Path, name: str
) -> tuple[Path, Path] | None:
    """Resolve ``home_root / skills_rel / name`` step by step from trusted ``home_root``.

    Returns ``(legacy_dir, resolved_legacy_dir)`` only when every component from ``home_root``
    down to ``name`` is a real directory with no symlink or junction redirection.
    """
    if skills_rel.is_absolute() or any(
        part in ("", ".", "..") for part in (*skills_rel.parts, name)
    ):
        return None
    if _is_link(home_root) or not home_root.is_dir():
        return None
    cur = home_root
    resolved_cur = home_root.resolve()
    for part in (*skills_rel.parts, name):
        cur = cur / part
        expected = resolved_cur / part
        if _is_link(cur) or not cur.is_dir():
            return None
        if cur.resolve() != expected:
            return None
        resolved_cur = expected
    return cur, resolved_cur


def is_tsw_legacy_skill(path: Path, name: str) -> bool:
    """Whether ``path`` holds the legacy ``<name>`` main-session skill that tsw rendered."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return False
    frontmatter: list[str] = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        frontmatter.append(line)
    else:
        return False
    has_name = any(line.strip() == f"name: {name}" for line in frontmatter)
    has_tsw_desc = any(
        line.startswith("description:") and "TaskSteward" in line for line in frontmatter
    )
    return has_name and has_tsw_desc and "# TaskSteward 主会话" in text


def has_removable_obsolete_skill(home_root: Path, skills_rel: Path, name: str) -> bool:
    """Whether a tsw-managed legacy skill file exists safely under ``home_root`` and can be
    cleaned up by :func:`remove_obsolete_skill`."""
    found = _safe_obsolete_skill_dir(home_root, skills_rel, name)
    if found is None:
        return False
    legacy, resolved_legacy = found
    skill = legacy / "SKILL.md"
    return (
        not _is_link(skill)
        and skill.is_file()
        and skill.resolve() == resolved_legacy / "SKILL.md"
        and is_tsw_legacy_skill(skill, name)
    )


def remove_obsolete_skill(home_root: Path, skills_rel: Path, name: str) -> bool:
    """Remove a legacy tsw-managed skill directory (``home_root / skills_rel / name / SKILL.md``).

    Every path component from ``home_root`` to ``SKILL.md`` is verified to stay inside
    ``home_root`` without symlinks or junctions, and ``SKILL.md`` is unlinked only when its
    content matches the legacy tsw skill. The directory is removed only when empty so any
    unknown sibling files stay intact. Returns whether the legacy skill was removed.
    """
    found = _safe_obsolete_skill_dir(home_root, skills_rel, name)
    if found is None:
        return False
    legacy, resolved_legacy = found
    skill = legacy / "SKILL.md"
    if (
        _is_link(skill)
        or not skill.is_file()
        or skill.resolve() != resolved_legacy / "SKILL.md"
        or not is_tsw_legacy_skill(skill, name)
    ):
        return False
    skill.unlink()
    with contextlib.suppress(OSError):
        legacy.rmdir()  # only when empty: any unknown files in the directory stay
    return True


def _has_link_redirect(home_root: Path, rel: Path) -> bool:
    cur = home_root
    resolved_cur = home_root.resolve()
    for part in rel.parts:
        cur = cur / part
        expected = resolved_cur / part
        if _is_link(cur):
            return True
        if not cur.exists():
            return False
        if cur.resolve() != expected:
            return True
        resolved_cur = expected
    return False


def kept_obsolete_skill_warnings(
    home_root: Path, skills_rels: Iterable[Path], name: str
) -> list[str]:
    """Warnings for any legacy ``<name>`` skill still present under ``home_root`` after render
    (e.g. a non-tsw skill of the same name or a symlinked path that render refused to delete)."""
    warnings: list[str] = []
    for skills_rel in skills_rels:
        legacy_rel = skills_rel / name
        skill_rel = legacy_rel / "SKILL.md"
        legacy = home_root / legacy_rel
        skill = home_root / skill_rel
        rel_display = legacy_rel.as_posix()
        if _has_link_redirect(home_root, legacy_rel) or _has_link_redirect(home_root, skill_rel):
            if legacy.exists() or _is_link(legacy) or _is_link(skill):
                warnings.append(
                    f"检测到符号链接或目录联接路径 {rel_display}，已跳过自动清理；"
                    f"若其遮蔽内置 /{name}，请手工检查处理"
                )
            continue
        if skill.is_file() and not is_tsw_legacy_skill(skill, name):
            warnings.append(
                f"保留了无法确认由 tsw 生成的 {rel_display}/SKILL.md（未自动删除）；"
                f"若它遮蔽内置 /{name}，请手工检查处理"
            )
    return warnings
