"""Legacy skill directory cleanup during ``tsw host render`` (T434)."""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

import pytest

from tsw.host.render import remove_obsolete_skill

pytestmark = pytest.mark.use_case("UC-HOST-004")


def test_removes_legacy_skill_file_and_empty_directory(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    legacy = skills / "orchestrate"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("---\nname: orchestrate\n---\nold\n", encoding="utf-8")

    assert remove_obsolete_skill(skills, "orchestrate") is True
    assert not legacy.exists()
    assert remove_obsolete_skill(skills, "orchestrate") is False


def test_unlinks_skill_md_but_preserves_unknown_files(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    legacy = skills / "orchestrate"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("old", encoding="utf-8")
    extra = legacy / "custom.md"
    extra.write_text("keep me", encoding="utf-8")

    assert remove_obsolete_skill(skills, "orchestrate") is True
    assert not (legacy / "SKILL.md").exists()
    assert extra.read_text(encoding="utf-8") == "keep me"


def test_leaves_directory_with_only_unknown_files_untouched(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    legacy = skills / "orchestrate"
    legacy.mkdir(parents=True)
    extra = legacy / "notes.txt"
    extra.write_text("keep me", encoding="utf-8")

    assert remove_obsolete_skill(skills, "orchestrate") is False
    assert extra.read_text(encoding="utf-8") == "keep me"


def test_does_not_follow_directory_links(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "SKILL.md"
    target.write_text("do not delete", encoding="utf-8")
    link = skills / "orchestrate"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True
        )
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert remove_obsolete_skill(skills, "orchestrate") is False
        assert target.read_text(encoding="utf-8") == "do not delete"
    finally:
        with contextlib.suppress(OSError):
            if os.name == "nt":
                link.rmdir()
            else:
                link.unlink()
