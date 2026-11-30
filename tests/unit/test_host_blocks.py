"""Host blocks in the instruction sources (CX006 §3.2).

The Claude Code output of every source is locked byte for byte to what it was before host
blocks existed: the digests below were taken from the sources at the commit before T371's
implementation (``git show 67518fd:<file> | sha256sum``), so an existing data directory renders
exactly the same files. A source that ``main`` changed since is locked to ``main``'s version when
it is merged in (the orchestrate skill at 5d73879, T375/T376/T379/T380). The Codex output keeps
none of the Claude-only tools.
"""

from __future__ import annotations

import hashlib

import pytest

from tsw.errors import TswError
from tsw.host import claude_code as cc
from tsw.host.host_blocks import expand
from tsw.roles import rendered_worker

pytestmark = pytest.mark.use_case("UC-CODEX-002")

BEFORE = {
    cc.ORCHESTRATE_SKILL: "6f29e61ef3022119e4bc8ad0e7bbc6448c92164c4b1800c4e06d4b70a7abd82e",
    cc.HANDLE_INPUT_SKILL: "5472aa662f287e3b50943e2b60ec4a312bec6003d1e390306161b27868e53574",
    cc.TASK_INTAKE_SKILL: "8a9b24fdb4d0646846a5ce55b5092387dc8606758ef77c811d6dafe5519d2f01",
    cc.GH_ACCOUNT_SKILL: "5f19b9221028ca41f568c8742f6ac2a204d359b1d616fc287c771b8fcf5e8ffa",
    cc.UPDATE_SKILL: "0444f3d647d42dd33c530ae12e7b978221f93d409ce1d6043635ca03eac38479",
    cc.DEMO_SKILL: "6cfee2b587bd66a7558f1a8d63dc13fe82b988059343b579cf8304790a0938b9",
    cc.CHANNEL_SKILLS["teams-chat"]: (
        "976025864c1ce108d980c5a9d0702e89873760e6009d843b7858f21fde3a1082"
    ),
}
WORKER_BEFORE = "d1d71d270d8b5e492953da8d491e6d3038f509dacf50003e09628cd566caf066"
CLAUDE_MD_BEFORE = "fa4478ceaf62f5a22ca915c74bcb7ec2373b3d01a41bfa791dfdbb86c90d1288"
CLAUDE_ONLY = ("start_session", "send_message", "SendMessage", "wrap_up", "ccd_", "CronCreate")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("source", list(BEFORE), ids=lambda p: p.name)
def test_the_claude_skills_are_byte_for_byte_what_they_were(source: object) -> None:
    assert digest(cc.skill_bytes(source)) == BEFORE[source]  # type: ignore[index]


def test_the_claude_worker_instructions_and_claude_md_are_unchanged() -> None:
    assert digest(rendered_worker("claude-code")) == WORKER_BEFORE
    assert digest(expand(cc.CLAUDE_MD, "claude-code").encode("utf-8")) == CLAUDE_MD_BEFORE


def test_the_codex_texts_name_codex_tools_only() -> None:
    worker = rendered_worker("codex").decode("utf-8")
    orchestrate = cc.skill_bytes(cc.ORCHESTRATE_SKILL, "codex").decode("utf-8")
    for text in (worker, orchestrate):
        assert "<!-- host:" not in text and "<!-- /host -->" not in text
        assert not [word for word in CLAUDE_ONLY if word in text]
    assert "`session_send`" in worker
    assert "session_launch" in orchestrate and "session_apply" in orchestrate
    agents = expand(cc.CLAUDE_MD, "codex")
    assert ".agents/skills" in agents and "hooks" in agents and "Claude" not in agents


def test_blocks_keep_the_hosts_part_and_drop_whole_marker_lines() -> None:
    source = (
        "a\n<!-- host: claude-code -->\nclaude line\n<!-- host: codex -->\ncodex line\n"
        "<!-- /host -->\nb <!-- host: codex -->inline<!-- /host -->c\n"
    )
    assert expand(source, "claude-code") == "a\nclaude line\nb c\n"
    assert expand(source, "codex") == "a\ncodex line\nb inlinec\n"
    assert expand("no blocks\n", "codex") == "no blocks\n"


@pytest.mark.parametrize(
    "broken",
    [
        "<!-- host: codex -->never closed",
        "closed <!-- /host --> without an opening",
        "<!-- host: vim -->x<!-- /host -->",
        "<!-- host: codex -->a<!-- host: codex -->b<!-- /host -->",
    ],
)
def test_a_broken_block_is_refused(broken: str) -> None:
    with pytest.raises(TswError) as raised:
        expand(broken, "codex")
    assert raised.value.details["reason"] == "host_block_invalid"
