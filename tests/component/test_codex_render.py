"""``tsw host render`` for a Codex data directory, and switching the main host (CX006 §2, §3).

Rendering writes the Codex files (``AGENTS.md``, ``.agents/skills``, the Codex worker
instructions, the generated plugin with absolute paths); switching host removes only the files
the other host's render recorded, and the worker instructions check compares the expansion for
the configured host.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.codex_harness import CODEX_CONFIG
from tests.machine_harness import Harness
from tsw.config import CONFIG_FILE
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import render as host_render
from tsw.host.claude_code import claude_md_text
from tsw.roles import rendered_worker, worker_copy

pytestmark = pytest.mark.use_case("UC-CODEX-002")


def configure(home: Home, config: dict[str, object]) -> None:
    path = home.root / CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, **config}), encoding="utf-8")


def test_a_codex_render_writes_agents_skills_worker_and_plugin(home: Home) -> None:
    configure(home, CODEX_CONFIG)
    out = host_render.render(home)
    assert out["host"] == "codex"
    root = home.root
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == claude_md_text(home, "codex")
    for name in ("orchestrate", "handle-input", "task-intake", "gh-account", "tsw-update"):
        text = (root / ".agents" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        assert "<!-- host:" not in text
    assert worker_copy(root).read_bytes() == rendered_worker("codex")
    mcp = json.loads(
        (root / "codex/marketplace/plugins/task-steward/.mcp.json").read_text(encoding="utf-8")
    )
    assert Path(mcp["mcpServers"]["tsw"]["args"][3]).is_absolute()
    assert not (root / "CLAUDE.md").exists() and not (root / ".claude").exists()


def test_switching_host_removes_only_what_the_other_render_wrote(home: Home) -> None:
    root = home.root
    claude = host_render.render(home)
    assert claude["host"] == "claude-code" and (root / "CLAUDE.md").is_file()
    mine = root / ".claude" / "skills" / "my-own" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("the user's skill", encoding="utf-8")
    configure(home, CODEX_CONFIG)
    codex = host_render.render(home)
    assert "CLAUDE.md" in codex["removed"]
    assert ".claude/skills/orchestrate/SKILL.md" in codex["removed"]
    assert not (root / "CLAUDE.md").exists()
    assert not (root / ".claude" / "skills" / "orchestrate").exists()
    assert mine.is_file()  # not render's
    assert (root / ".claude" / "settings.json").is_file()  # merged with the user's rules
    configure(home, {})
    back = host_render.render(home)
    assert "AGENTS.md" in back["removed"] and not (root / "AGENTS.md").exists()
    assert not (root / "codex").exists() and not (root / ".agents").exists()
    assert worker_copy(root).read_bytes() == rendered_worker("claude-code")


def test_a_start_wants_the_worker_instructions_for_the_configured_host(home: Home) -> None:
    host_render.render(home)  # Claude Code's instructions
    configure(home, CODEX_CONFIG)
    h = Harness(home, CODEX_CONFIG)
    h.register("T001")
    h.plan("T001")
    with pytest.raises(TswError) as raised:
        h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    assert raised.value.details["reason"] == "worker_instructions_stale"
    host_render.render(home)
    out = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    name = out["events"][0]["data"]["session_name"]
    assert out["prompt"].startswith(f"tsw-session: {name}\n\n# TaskSteward worker")
