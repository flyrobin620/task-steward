"""Design section references must resolve (docs/development/docs.md).

A reference names a design document and a section of it (``DN<nnn> §<n>``, ``CC<nnn> §<n>.<m>``,
``DN<nnn> 附录 <X>``). The document must exist under ``docs/design/`` and have a heading with that
number. References to another repository's documents (``workdeck DN<nnn> §<n>``) are not checked;
a bare ``§<n>`` without a document is not checked either, because its document is only known from
the context. When a reference uses a number from before the documents were split, the message
names the new location from ``docs/design/section-map.md``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from tools.checks.privacy import BINARY_SUFFIXES

SECTION_MAP = "docs/design/section-map.md"
# files that quote old numbers on purpose: the map itself and the tests of this check
EXEMPT = {SECTION_MAP, "tests/unit/test_design_refs.py"}

_DOC = re.compile(r"^docs/design/(?:[a-z-]+/)?((?:DN|CC|CX|CP)\d{3})-[^/]*\.md$")
_HEADING = re.compile(r"^#{2,6} (?:(附录 [A-Z])：|(\d+[a-z]?(?:\.\d+[a-z]?)*)\.? )")
_REF = re.compile(
    r"(?<![A-Za-z0-9_])((?:DN|CC|CX|CP)\d{3})(?![A-Za-z0-9_]) ?"
    r"(?:§ ?(\d+[a-z]?(?:\.\d+[a-z]?)*)|附录 ?([A-Z])(?![A-Za-z0-9_]))"
)
# the text before a reference to another repository's document; it may run across a line break
_OTHER_REPO = re.compile(r"(?:workdeck|orchestrator-agent)\s+(?:(?:#|//)\s*)?(?:的 ?)?$")
_MAP_ROW = re.compile(r"^\| ([A-Z]{2}\d{3} (?:§\S+|附录 [A-Z])) \|[^|]*\| \[([^\]]+)\]")


def headings(text: str) -> set[str]:
    """The section numbers (``6``, ``8.9.5a``) and appendices (``附录 A``) of a document."""
    keys: set[str] = set()
    fence = False
    for line in text.split("\n"):
        if line.startswith("```"):
            fence = not fence
            continue
        match = None if fence else _HEADING.match(line)
        if match:
            keys.add(match.group(1) or match.group(2))
    return keys


def old_locations(root: Path) -> dict[str, str]:
    """Old reference -> new location, from the section map (empty when there is none)."""
    path = root / SECTION_MAP
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").split("\n"):
        match = _MAP_ROW.match(line)
        if match:
            out[match.group(1)] = match.group(2)
    return out


def check(files: Iterable[Path], root: Path) -> list[str]:
    files = list(files)
    docs: dict[str, set[str]] = {}
    for path in files:
        match = _DOC.match(path.relative_to(root).as_posix())
        if match:
            docs[match.group(1)] = headings(path.read_text(encoding="utf-8"))
    moved = old_locations(root)
    problems: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() in BINARY_SUFFIXES | {".html", ".svg"} or rel in EXEMPT:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for match in _REF.finditer(text):
            if _OTHER_REPO.search(text[max(0, match.start() - 40) : match.start()]):
                continue
            line = text.count("\n", 0, match.start()) + 1
            doc, section, letter = match.groups()
            key = f"附录 {letter}" if letter else section
            shown = f"{doc} {key}" if letter else f"{doc} §{key}"
            if doc not in docs:
                problems.append(f"{rel}:{line}: 引用的设计文档不存在：{shown}")
            elif key not in docs[doc]:
                hint = f"；这是拆分前的编号，现在是 {moved[shown]}" if shown in moved else ""
                problems.append(
                    f"{rel}:{line}: 引用的章节不存在：{shown}{hint}（见 {SECTION_MAP}）"
                )
    return problems
