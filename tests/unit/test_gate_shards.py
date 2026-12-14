"""How ``tools/gate.py`` splits a tier's test files into parallel pytest processes."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tools import gate
from tools.gate import _alone, _shards


def test_gate_child_does_not_inherit_host_or_git_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = [
        "COPILOT_AGENT_SESSION_ID",
        "copilot_session_cwd",
        "CODEX_HOME",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "GIT_CONFIG_PARAMETERS",
    ]
    for key in keys:
        monkeypatch.setenv(key, "outer")
    code, output = gate._run(
        [
            sys.executable,
            "-c",
            "import os, sys; print([k for k in sys.argv[1:] if k in os.environ])",
            *keys,
        ]
    )
    assert (code, output) == (0, "[]")
    assert all(os.environ[key] == "outer" for key in keys)


def _write(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#" * size, encoding="utf-8")
    return path


def test_every_test_file_is_in_exactly_one_shard_subdirectories_included(tmp_path: Path) -> None:
    tier = tmp_path / "component"
    files = {
        _write(tier / "test_big.py", 900),
        _write(tier / "test_mid.py", 500),
        _write(tier / "test_small.py", 100),
        _write(tier / "nested" / "test_deep.py", 400),
        _write(tier / "other_test.py", 300),
    }
    _write(tier / "helpers.py", 5000)
    _write(tier / "conftest.py", 5000)

    shards = _shards(tier, 3)

    assert len(shards) == 3
    flat = [path for shard in shards for path in shard]
    assert sorted(flat) == sorted(files)
    sizes = sorted(sum(path.stat().st_size for path in shard) for shard in shards)
    assert sizes == [600, 700, 900]
    assert _shards(tier, 3) == shards


def test_no_more_shards_than_files_and_one_job_is_one_shard(tmp_path: Path) -> None:
    tier = tmp_path / "unit"
    _write(tier / "test_a.py", 10)
    _write(tier / "test_b.py", 20)

    assert len(_shards(tier, 8)) == 2
    assert _shards(tier, 1) == [[tier / "test_a.py", tier / "test_b.py"]]


def test_a_tier_without_test_files_runs_the_directory(tmp_path: Path) -> None:
    tier = tmp_path / "surface"
    tier.mkdir()

    assert _shards(tier, 4) == [[tier]]


def test_a_file_marked_alone_is_in_no_shard_and_runs_on_its_own(tmp_path: Path) -> None:
    tier = tmp_path / "surface"
    _write(tier / "test_a.py", 10)
    _write(tier / "test_b.py", 20)
    browser = tier / "test_browser.py"
    browser.write_text("import pytest\n\npytestmark = pytest.mark.alone\n", encoding="utf-8")
    # Only a module-level pytestmark counts: a test that mentions the mark is still parallel.
    mention = tier / "test_mention.py"
    mention.write_text("def test_x():\n    pytestmark = pytest.mark.alone\n", encoding="utf-8")

    shards = _shards(tier, 8)

    assert sorted(path for shard in shards for path in shard) == sorted(
        [tier / "test_a.py", tier / "test_b.py", mention]
    )
    assert _alone(tier) == [browser]


def test_a_tier_of_files_that_run_alone_has_no_parallel_shard(tmp_path: Path) -> None:
    tier = tmp_path / "surface"
    only = tier / "test_only.py"
    only.parent.mkdir(parents=True)
    only.write_text("import pytest\npytestmark = pytest.mark.alone\n", encoding="utf-8")

    assert _shards(tier, 4) == []
    assert _alone(tier) == [only]


def test_host_runs_the_core_tests_and_that_hosts_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--host`` (DN049 §3.8): a host's tests are in ``hosts/<host>/``; the others are left out."""
    tier = tmp_path / "unit"
    core = _write(tier / "test_core.py", 10)
    claude = _write(tier / "hosts" / "claude_code" / "test_claude.py", 10)
    other = _write(tier / "hosts" / "other_host" / "test_other.py", 10)
    everything = {path for shard in _shards(tier, 4) for path in shard}
    assert everything == {core, claude, other}
    monkeypatch.setattr(gate, "HOST", ["claude-code"])
    chosen = {path for shard in _shards(tier, 4) for path in shard}
    assert chosen == {core, claude}
