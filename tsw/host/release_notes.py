"""The release notes: what an update brings the user (DN030 §3.1, T400).

``tsw/release_notes.json`` in the product repository lists one note per user-visible change, in
order: ``n`` (from 1, consecutive, never reused), ``date`` (the merge day), ``kind``
(``feature``, ``change`` or ``fix``) and one sentence in Chinese (``zh``) and English (``en``).
The notes an update brings are those in the target commit's file numbered above the highest one
in the starting commit's file; files are always read at a commit, so the running code never
loads them (category ``docs`` in ``tsw.host.update_plan``). A commit from before the file has no
notes.

Pure functions over the file's text, plus :func:`at` and :func:`between` that read it from git.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.host.version import REPO_ROOT, git

PATH = "tsw/release_notes.json"
KINDS = ("feature", "change", "fix")
MAX_CHARS = {"zh": 80, "en": 160}
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
KIND_WORDS = {
    "zh": {"feature": "新功能", "change": "改进", "fix": "修复"},
    "en": {"feature": "New", "change": "Changed", "fix": "Fixed"},
}


def parse(text: str | None) -> list[dict[str, Any]]:
    """The notes in a file's text, oldest first; an absent or unreadable file has none."""
    if not text:
        return []
    try:
        data: Any = json.loads(text)
    except ValueError:
        return []
    found: Any = cast("dict[str, Any]", data).get("notes") if isinstance(data, dict) else None
    notes = [
        cast("dict[str, Any]", n) for n in cast("list[Any]", found or []) if isinstance(n, dict)
    ]
    return sorted((n for n in notes if isinstance(n.get("n"), int)), key=lambda n: int(n["n"]))


def problems(text: str) -> list[str]:
    """What is wrong with a release notes file (the unit test runs it on the real file)."""
    try:
        data: Any = json.loads(text)
    except ValueError as exc:
        return [f"不是合法的 JSON：{exc}"]
    if not isinstance(data, dict) or not isinstance(
        cast("dict[str, Any]", data).get("notes"), list
    ):
        return ['顶层应为 {"notes": [...]}']
    out: list[str] = []
    last_date = ""
    for index, raw in enumerate(cast("list[Any]", cast("dict[str, Any]", data)["notes"])):
        where = f"第 {index + 1} 条"
        if not isinstance(raw, dict):
            out.append(f"{where}不是对象")
            continue
        note = cast("dict[str, Any]", raw)
        extra = sorted(set(note) - {"n", "date", "kind", "zh", "en"})
        if extra:
            out.append(f"{where}有未知字段 {extra}")
        if note.get("n") != index + 1:
            out.append(f"{where}的编号应为 {index + 1}（连续、不重复），实际为 {note.get('n')!r}")
        date = note.get("date")
        if not isinstance(date, str) or not DATE.match(date):
            out.append(f"{where}的日期应为 YYYY-MM-DD")
        elif date < last_date:
            out.append(f"{where}的日期 {date} 早于前一条 {last_date}")
        else:
            last_date = date
        if note.get("kind") not in KINDS:
            out.append(f"{where}的 kind 应为 {'、'.join(KINDS)} 之一")
        for language, limit in MAX_CHARS.items():
            words = note.get(language)
            if not isinstance(words, str) or not words.strip():
                out.append(f"{where}缺少 {language}")
            elif len(words) > limit:
                out.append(f"{where}的 {language} 超过 {limit} 个字符（{len(words)}）")
    return out


def at(commit: str | None, repo: Path = REPO_ROOT) -> list[dict[str, Any]]:
    """The notes in a commit's file; the work tree's file when ``commit`` is None."""
    if commit is None:
        path = repo / PATH
        return parse(path.read_text(encoding="utf-8") if path.is_file() else None)
    return parse(git(repo, "show", f"{commit}:{PATH}"))


def newest(notes: Sequence[Mapping[str, Any]]) -> int:
    """The highest note number, 0 without notes."""
    return max((int(n["n"]) for n in notes), default=0)


def between(base: str | None, target: str | None, repo: Path = REPO_ROOT) -> list[dict[str, Any]]:
    """The notes ``target`` has and ``base`` does not (numbered above ``base``'s highest),
    oldest first. ``base`` None counts every note."""
    floor = newest(at(base, repo)) if base else 0
    return [n for n in at(target, repo) if int(n["n"]) > floor]


def language_key(tag: str | None) -> str:
    """``zh`` for a Chinese ``control.language``, ``en`` otherwise."""
    return "zh" if str(tag or "").lower().startswith("zh") else "en"


def line(note: Mapping[str, Any], language: str) -> str:
    """One note as a line: kind, sentence and date."""
    words = KIND_WORDS[language].get(str(note.get("kind")), str(note.get("kind")))
    text = note.get(language) or note.get("en") or note.get("zh") or ""
    return (
        f"[{words}] {text}（{note.get('date')}）"
        if language == "zh"
        else (f"[{words}] {text} ({note.get('date')})")
    )


def lines(notes: Sequence[Mapping[str, Any]], language: str) -> list[str]:
    """Notes newest first, one line each."""
    return [line(n, language) for n in sorted(notes, key=lambda n: -int(n["n"]))]
