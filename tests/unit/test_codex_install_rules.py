"""Removing the T369 POC's ``[mcp_servers.tsw]`` from Codex's ``config.toml`` (CX006 §8 step 3).

Only the ``mcp_servers.tsw`` tables go; everything else in the file stays byte for byte: other
tables, comments, order and line endings. A ``mcp_servers.tsw`` written some other way is left
alone and reported.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tsw.host import codex_install as ci

UC = "UC-CODEX-005"

CONFIG = """\
# my Codex settings
model = "gpt-6-astra"

[mcp_servers.tsw]
command = 'C:\\Python\\python.exe'
args = [
  "-X",
  "[not a table]",
]
description = \"\"\"
[mcp_servers.other]
\"\"\"

[mcp_servers.tsw.env]
TSW_HOME = 'C:\\data'

# the browser server
[mcp_servers.browser]
command = "npx"

[ mcp_servers . "tsw" . tools ]
x = 1
[marketplaces.task-steward-local]
source_type = "local"
"""

EXPECTED = """\
# my Codex settings
model = "gpt-6-astra"

# the browser server
[mcp_servers.browser]
command = "npx"

[marketplaces.task-steward-local]
source_type = "local"
"""


@pytest.mark.use_case(UC)
def test_only_the_tsw_tables_go_and_the_rest_stays_byte_for_byte() -> None:
    found = ci.without_tsw_tables(CONFIG)
    assert found.text == EXPECTED
    assert found.removed == [
        "[mcp_servers.tsw]",
        "[mcp_servers.tsw.env]",
        "[mcp_servers.tsw.tools]",
    ]
    assert found.unsupported == []


@pytest.mark.use_case(UC)
def test_line_endings_are_kept() -> None:
    crlf = CONFIG.replace("\n", "\r\n")
    found = ci.without_tsw_tables(crlf)
    assert found.text == EXPECTED.replace("\n", "\r\n")
    assert "\n" not in found.text.replace("\r\n", "")


@pytest.mark.use_case(UC)
def test_without_a_tsw_table_nothing_changes() -> None:
    text = '[mcp_servers.tswx]\ncommand = "x"\n\n[mcp_servers.other.tsw]\ny = 1\n'
    found = ci.without_tsw_tables(text)
    assert found.text == text and not found.changed and found.unsupported == []
    assert ci.without_tsw_tables("").text == ""


@pytest.mark.use_case(UC)
def test_a_tsw_server_written_another_way_is_reported_not_changed() -> None:
    for text in (
        'mcp_servers.tsw.command = "x"\n',
        '[mcp_servers]\ntsw = { command = "x" }\n',
        '[mcp_servers]\ntsw.command = "x"\n',
        'mcp_servers = { tsw = { command = "x" } }\n',
    ):
        found = ci.without_tsw_tables(text)
        assert found.text == text and found.unsupported, text


@pytest.mark.use_case(UC)
def test_the_file_is_backed_up_and_only_the_entry_removed(tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    config = home / "config.toml"
    config.write_bytes(CONFIG.replace("\n", "\r\n").encode("utf-8"))
    env = {**os.environ, "CODEX_HOME": str(home)}
    assert ci.user_entry(env)["tables"] == [
        "[mcp_servers.tsw]",
        "[mcp_servers.tsw.env]",
        "[mcp_servers.tsw.tools]",
    ]
    report = ci.remove_user_entry(env)
    assert report["changed"] is True
    backup = Path(report["backup"])
    assert backup.parent == home and backup.name.startswith("config.toml.tsw-backup-")
    assert backup.read_bytes() == CONFIG.replace("\n", "\r\n").encode("utf-8")
    assert config.read_bytes() == EXPECTED.replace("\n", "\r\n").encode("utf-8")
    # Again: nothing left to remove, no second backup.
    again = ci.remove_user_entry(env)
    assert again["changed"] is False and len(list(home.glob("config.toml.tsw-backup-*"))) == 1
    # No file: nothing to do.
    assert ci.remove_user_entry({**env, "CODEX_HOME": str(tmp_path / "none")})["changed"] is False


@pytest.mark.use_case(UC)
def test_an_entry_written_another_way_is_not_touched(tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    text = '[mcp_servers]\ntsw = { command = "x" }\n'
    (home / "config.toml").write_text(text, encoding="utf-8")
    report = ci.remove_user_entry({**os.environ, "CODEX_HOME": str(home)})
    assert report["changed"] is False and report["unsupported"] and "手工" in report["note"]
    assert (home / "config.toml").read_text(encoding="utf-8") == text
    assert not list(home.glob("config.toml.tsw-backup-*"))


@pytest.mark.use_case(UC)
def test_paths_compare_without_the_long_path_prefix() -> None:
    assert ci.norm_root("\\\\?\\C:\\Data\\codex\\marketplace") == ci.norm_root(
        "c:\\data\\codex\\marketplace"
    )


SECRET = "sekrit-value-0123456789"


@pytest.mark.use_case(UC)
def test_diagnostics_name_lines_and_keys_but_never_values_or_comments() -> None:
    """Review r11 F17: a value or a comment on a reported line can be a secret."""
    dotted = f'model = "x"\nmcp_servers.tsw.env.API_TOKEN = "{SECRET}"  # {SECRET}\n'
    found = ci.without_tsw_tables(dotted)
    assert found.unsupported == [
        {"line": 2, "key": "mcp_servers.tsw.env.API_TOKEN", "form": "dotted key"}
    ]
    inline = f'[mcp_servers]\ntsw = {{ command = "x", env = {{ TOKEN = "{SECRET}" }} }}\n'
    found = ci.without_tsw_tables(inline)
    assert found.unsupported == [{"line": 2, "key": "mcp_servers.tsw", "form": "inline table"}]
    root = f'mcp_servers = {{ tsw = {{ token = "{SECRET}" }} }}\n'
    assert ci.without_tsw_tables(root).unsupported == [
        {"line": 1, "key": "mcp_servers", "form": "inline table"}
    ]
    # A header's trailing comment is not repeated either.
    header = f'[mcp_servers.tsw] # token {SECRET}\ncommand = "x"\n'
    removal = ci.without_tsw_tables(header)
    assert removal.removed == ["[mcp_servers.tsw]"] and removal.text == ""
    for text in (dotted, inline, root, header):
        assert SECRET not in repr(ci.without_tsw_tables(text).removed)
        assert SECRET not in repr(ci.without_tsw_tables(text).unsupported)
