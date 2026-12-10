"""Legacy skill directory cleanup during ``tsw host render`` (T434)."""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

import pytest

from tsw.host.render import (
    has_removable_obsolete_skill,
    kept_obsolete_skill_warnings,
    remove_obsolete_skill,
)

pytestmark = pytest.mark.use_case("UC-HOST-004")

LEGACY_TSW_SKILL = (
    '---\nname: orchestrate\ndescription: "TaskSteward 主会话流程"\n---\n\n# TaskSteward 主会话\n'
)
SKILLS_REL = Path(".claude") / "skills"


def _link_dir(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def _unlink_dir(link: Path) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_removes_legacy_skill_file_and_empty_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    legacy = home / SKILLS_REL / "orchestrate"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text(LEGACY_TSW_SKILL, encoding="utf-8")

    assert has_removable_obsolete_skill(home, SKILLS_REL, "orchestrate") is True
    assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is True
    assert not legacy.exists()
    assert has_removable_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
    assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
    assert kept_obsolete_skill_warnings(home, [SKILLS_REL], "orchestrate") == []


def test_unlinks_tsw_skill_md_but_preserves_unknown_sibling_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    legacy = home / SKILLS_REL / "orchestrate"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text(LEGACY_TSW_SKILL, encoding="utf-8")
    extra = legacy / "custom.md"
    extra.write_text("keep me", encoding="utf-8")

    assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is True
    assert not (legacy / "SKILL.md").exists()
    assert extra.read_text(encoding="utf-8") == "keep me"


def test_preserves_user_installed_skill_with_same_name_and_warns(tmp_path: Path) -> None:
    home = tmp_path / "home"
    legacy = home / SKILLS_REL / "orchestrate"
    legacy.mkdir(parents=True)
    user_skill = legacy / "SKILL.md"
    user_skill.write_text(
        "---\nname: orchestrate\ndescription: Custom user workflow\n---\n# My skill\n",
        encoding="utf-8",
    )

    assert has_removable_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
    assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
    assert user_skill.is_file()
    warnings = kept_obsolete_skill_warnings(home, [SKILLS_REL], "orchestrate")
    assert len(warnings) == 1 and ".claude/skills/orchestrate/SKILL.md" in warnings[0]


def test_leaves_directory_with_only_unknown_files_untouched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    legacy = home / SKILLS_REL / "orchestrate"
    legacy.mkdir(parents=True)
    extra = legacy / "notes.txt"
    extra.write_text("keep me", encoding="utf-8")

    assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
    assert extra.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("link_level", ["parent", "skills", "orchestrate"])
def test_does_not_follow_directory_links_at_any_level(tmp_path: Path, link_level: str) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    if link_level == "parent":
        target_dir = outside / "skills" / "orchestrate"
        target_dir.mkdir(parents=True)
        link = home / ".claude"
        link_target = outside
    elif link_level == "skills":
        target_dir = outside / "orchestrate"
        target_dir.mkdir(parents=True)
        (home / ".claude").mkdir()
        link = home / ".claude" / "skills"
        link_target = outside
    else:
        target_dir = outside
        target_dir.mkdir(parents=True)
        (home / ".claude" / "skills").mkdir(parents=True)
        link = home / ".claude" / "skills" / "orchestrate"
        link_target = outside
    target = target_dir / "SKILL.md"
    target.write_text(LEGACY_TSW_SKILL, encoding="utf-8")
    _link_dir(link, link_target)
    try:
        assert has_removable_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
        assert remove_obsolete_skill(home, SKILLS_REL, "orchestrate") is False
        assert target.read_text(encoding="utf-8") == LEGACY_TSW_SKILL
        warnings = kept_obsolete_skill_warnings(home, [SKILLS_REL], "orchestrate")
        assert len(warnings) == 1 and "链接" in warnings[0]
    finally:
        _unlink_dir(link)
