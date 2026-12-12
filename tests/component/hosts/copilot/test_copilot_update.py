"""Copilot self-update on real git, ledger, config and rendered files (CP030)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.machine_harness import Harness
from tsw.config import load_config
from tsw.home import Home, record_render
from tsw.host import self_update as su
from tsw.host import update_plan as up
from tsw.hosts.copilot import Copilot

pytestmark = pytest.mark.use_case("UC-HOST-009")


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _commit(repo: Path, files: dict[str, str], subject: str) -> str:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


def _copilot_harness(home: Home, **extra_update: object) -> Harness:
    base = Copilot().default_config()
    cfg = {
        "plugins": base["plugins"],
        "roles": {
            **base["roles"],
            "reviewer": {"session": "copilot-cli", "model": "claude-opus-5-5"},
        },
        "scheduling": base["scheduling"],
        "update": {**base["update"], **extra_update},
    }
    return Harness(home, cfg)


def test_copilot_update_plan_uses_reload_mcp_and_detects_hooks_and_rebuild(
    home: Home, tmp_path: Path
) -> None:
    h = _copilot_harness(home)
    repo = tmp_path / "product"
    repo.mkdir()
    _git(repo, "init", "-q")
    c1 = _commit(
        repo,
        {
            "tsw/ledger.py": "x = 1\n",
            "tsw/projection.py": "REDUCER_VERSION = 5\n",
            "tsw/hosts/copilot/install.py": "HOOK_EVENTS = ('sessionStart',)\n",
            "tsw/hosts/copilot/integration.py": 'AGENTS_MD = """# old\n"""\n',
        },
        "first",
    )
    c2 = _commit(
        repo,
        {
            "tsw/ledger.py": "x = 2\n",
            "tsw/hosts/copilot/integration.py": 'AGENTS_MD = """# new\n"""\n',
        },
        "runtime and instructions change",
    )
    c3 = _commit(
        repo,
        {"tsw/hosts/copilot/install.py": "HOOK_EVENTS = ('sessionStart', 'preToolUse')\n"},
        "hooks wiring change",
    )
    c4 = _commit(repo, {"tsw/projection.py": "REDUCER_VERSION = 6\n"}, "projection bump")

    record_render(home, {"commit": c1, "dirty": False, "at": "t"})
    cfg = load_config(home)
    assert cfg.valid, cfg.problems

    # 1. Runtime + AGENTS.md change -> both reload_mcp and instructions(compact), no terminal.
    with h.ledger.view() as conn:
        plan_runtime = up.build(
            home, env=os.environ, config=cfg.values, conn=conn, to=c2, running=[c1], repo=repo
        )
    assert plan_runtime["terminal"]["recommended"] is False
    by_name_rt = {a["action"]: a for a in plan_runtime["actions"]}
    reload_rt = by_name_rt["reload"]
    assert reload_rt["mode"] == "reload_mcp" and "hooks_changed" not in reload_rt
    assert by_name_rt["instructions"]["mode"] == "compact"

    # 2. Runtime + hooks wiring change -> hooks_changed=True, still no terminal recommended.
    with h.ledger.view() as conn:
        plan_hooks = up.build(
            home, env=os.environ, config=cfg.values, conn=conn, to=c3, running=[c1], repo=repo
        )
    assert plan_hooks["terminal"]["recommended"] is False
    reload_hk = next(a for a in plan_hooks["actions"] if a["action"] == "reload")
    assert reload_hk["mode"] == "reload_mcp" and reload_hk["hooks_changed"] is True
    assert "新建会话自动生效" in reload_hk["how"]

    # 3. Projection bump (preview) -> terminal recommended for ledger_rebuild.
    _git(repo, "checkout", "-q", c3)
    with h.ledger.view() as conn:
        plan_rebuild = up.build(
            home, env=os.environ, config=cfg.values, conn=conn, to=c4, running=[c1], repo=repo
        )
    assert plan_rebuild["terminal"]["recommended"] is True
    assert plan_rebuild["terminal"]["reasons"] == ["ledger_rebuild"]


def test_copilot_rendered_update_skill_uses_mcp_reload_without_claude_leaks(home: Home) -> None:
    _copilot_harness(home)
    Copilot().render_instructions(home)
    skill = (home.root / ".github" / "skills" / "tsw-update" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "/mcp reload" in skill
    assert "新建会话自动生效" in skill
    assert "tsw/hosts/copilot/slots.md" in skill
    assert "CP030" in skill
    assert "Claude app" not in skill
    assert "wrap_up" not in skill


@pytest.mark.use_case("UC-HOST-010")
def test_terminal_self_update_on_copilot_outputs_mcp_reload_step(
    home: Home, tmp_path: Path
) -> None:
    h = _copilot_harness(home)
    repo = tmp_path / "product"
    repo.mkdir()
    _git(repo, "init", "-q")
    c1 = _commit(repo, {"tsw/ledger.py": "x = 1\n"}, "first")
    c2 = _commit(repo, {"tsw/ledger.py": "x = 2\n"}, "second")
    record_render(home, {"commit": c1, "dirty": False, "at": "t"})

    result = su.run(
        home,
        h.ledger,
        env=dict(os.environ),
        options=su.Options(yes=True, running=[c1]),
        ask=lambda _prompt, default: default,
        repo=repo,
    )
    assert result["to"] == c2
    assert any("/mcp reload" in step for step in result["user_steps"])
    assert not any("完全退出并重新打开" in step for step in result["user_steps"])
