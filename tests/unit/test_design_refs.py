"""The design section reference check (tools/checks/design_refs.py) on synthetic repositories:
each rule fails on an input made to break it."""

from __future__ import annotations

from pathlib import Path

from tools.checks import design_refs

DN001 = """# DN001 示例

## 1. 背景

### 1.2a 小节

```
## 9. 代码块中的标题不算
```

## 附录 A：备选方案存档
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _repo(root: Path, **files: str) -> list[Path]:
    _write(root / "docs" / "design" / "DN001-example.md", DN001)
    _write(root / "docs" / "design" / "claude-code" / "CC001-example.md", "# CC001\n\n## 1. 做法\n")
    for name, text in files.items():
        _write(root / name.replace("__", "/"), text)
    return sorted(path for path in root.rglob("*") if path.is_file())


def test_references_to_existing_sections_pass(tmp_path: Path) -> None:
    files = _repo(
        tmp_path,
        **{"tsw__a.py": "# DN001 §1, DN001 §1.2a, DN001 附录 A, CC001 §1, CC001 § 1\n"},
    )
    assert design_refs.check(files, tmp_path) == []


def test_a_missing_section_fails(tmp_path: Path) -> None:
    files = _repo(tmp_path, **{"tsw__a.py": "x = 1\n# 见 DN001 §2\n"})
    assert design_refs.check(files, tmp_path) == [
        "tsw/a.py:2: 引用的章节不存在：DN001 §2（见 docs/design/section-map.md）"
    ]


def test_a_heading_inside_a_code_block_is_not_a_section(tmp_path: Path) -> None:
    files = _repo(tmp_path, **{"README.md": "见 DN001 §9。\n"})
    assert design_refs.check(files, tmp_path) == [
        "README.md:1: 引用的章节不存在：DN001 §9（见 docs/design/section-map.md）"
    ]


def test_a_missing_appendix_fails(tmp_path: Path) -> None:
    files = _repo(tmp_path, **{"README.md": "见DN001 附录 B。\n"})
    assert design_refs.check(files, tmp_path) == [
        "README.md:1: 引用的章节不存在：DN001 附录 B（见 docs/design/section-map.md）"
    ]


def test_a_missing_document_fails(tmp_path: Path) -> None:
    files = _repo(tmp_path, **{"README.md": "见 CX001 §1。\n"})
    assert design_refs.check(files, tmp_path) == ["README.md:1: 引用的设计文档不存在：CX001"]


def test_a_reference_wrapped_across_lines_is_checked(tmp_path: Path) -> None:
    files = _repo(
        tmp_path,
        **{
            "tsw__a.py": '"""Text, DN001\n    §2."""\n# see DN001\n# §1, CC001\n# §3\n',
            "README.md": "见 DN001\n附录 B。\n",
        },
    )
    assert design_refs.check(files, tmp_path) == [
        "README.md:1: 引用的章节不存在：DN001 附录 B（见 docs/design/section-map.md）",
        "tsw/a.py:1: 引用的章节不存在：DN001 §2（见 docs/design/section-map.md）",
        "tsw/a.py:4: 引用的章节不存在：CC001 §3（见 docs/design/section-map.md）",
    ]


def test_every_section_of_a_chain_is_checked(tmp_path: Path) -> None:
    files = _repo(
        tmp_path, **{"README.md": "见 DN001 §1、§1.2a 与 §3，DN001 §1–§4；不带文档的 §5 不查。\n"}
    )
    assert design_refs.check(files, tmp_path) == [
        "README.md:1: 引用的章节不存在：DN001 §3（见 docs/design/section-map.md）",
        "README.md:1: 引用的章节不存在：DN001 §4（见 docs/design/section-map.md）",
    ]


def test_the_section_map_is_checked_only_in_its_new_locations(tmp_path: Path) -> None:
    files = _repo(
        tmp_path,
        **{
            "docs__design__section-map.md": (
                "| 旧位置 | 旧标题 | 新位置 |\n| --- | --- | --- |\n"
                "| DN001 §3 | 角色 | [DN001 §1](DN001-example.md) |\n"
                "| DN001 §4 | 架构 | [DN001 §2](DN001-example.md) |\n"
            ),
        },
    )
    assert design_refs.check(files, tmp_path) == [
        "docs/design/section-map.md:4: 引用的章节不存在：DN001 §2（见 docs/design/section-map.md）"
    ]


def test_an_old_number_names_its_new_location(tmp_path: Path) -> None:
    files = _repo(
        tmp_path,
        **{
            "docs__design__section-map.md": (
                "| 旧位置 | 旧标题 | 新位置 |\n| --- | --- | --- |\n"
                "| DN001 §3 | 角色 | [DN001 §1](DN001-example.md) |\n"
            ),
            "README.md": "见 DN001 §3。\n",
        },
    )
    assert design_refs.check(files, tmp_path) == [
        "README.md:1: 引用的章节不存在：DN001 §3；这是拆分前的编号，现在是 DN001 §1"
        "（见 docs/design/section-map.md）"
    ]


def test_references_to_another_repository_are_not_checked(tmp_path: Path) -> None:
    files = _repo(
        tmp_path,
        **{
            "tsw__a.py": "# the workdeck\n# DN005 §11.3 attribute\n",
            "README.md": "workdeck DN005 §5 与 workdeck 的 DN001 §7、orchestrator-agent DN002 §1\n",
        },
    )
    assert design_refs.check(files, tmp_path) == []


def test_views_and_text_that_is_not_utf8_are_skipped(tmp_path: Path) -> None:
    files = _repo(tmp_path, **{"README.html": "<p>DN001 §7</p>\n"})
    (tmp_path / "data.bin").write_bytes(b"\xff\xfe DN001 \xa77")
    files.append(tmp_path / "data.bin")
    assert design_refs.check(files, tmp_path) == []
