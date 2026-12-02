"""Host blocks in the instruction sources (CX006 §3.2).

The Claude Code output of every source is locked byte for byte to what it was before host
blocks existed: the digests below were taken from the sources at the commit before T371's
implementation (``git show 67518fd:<file> | sha256sum``), so an existing data directory renders
exactly the same files. A source that ``main`` changed since is locked to ``main``'s version when
it is merged in (the orchestrate and task-intake skills and the worker instructions at 46b0046).
The Codex output keeps none of the Claude-only tools.
"""

from __future__ import annotations

import hashlib

import pytest

from tsw.errors import TswError
from tsw.host import claude_code as cc
from tsw.host import codex_host
from tsw.host.host_blocks import expand
from tsw.roles import rendered_worker

pytestmark = pytest.mark.use_case("UC-CODEX-002")

BEFORE = {
    cc.ORCHESTRATE_SKILL: "2890cda5c37ac88f6cc932b064b85801daa3b3c7f5ceaa603d0b9c5cc95f004e",
    cc.HANDLE_INPUT_SKILL: "5472aa662f287e3b50943e2b60ec4a312bec6003d1e390306161b27868e53574",
    cc.TASK_INTAKE_SKILL: "cf5f5f271734c5cad2a880456a1ef57b33494f3c37eb0691b5451a6007669b6d",
    cc.GH_ACCOUNT_SKILL: "5f19b9221028ca41f568c8742f6ac2a204d359b1d616fc287c771b8fcf5e8ffa",
    cc.UPDATE_SKILL: "0444f3d647d42dd33c530ae12e7b978221f93d409ce1d6043635ca03eac38479",
    cc.DEMO_SKILL: "6cfee2b587bd66a7558f1a8d63dc13fe82b988059343b579cf8304790a0938b9",
    cc.CHANNEL_SKILLS["teams-chat"]: (
        "976025864c1ce108d980c5a9d0702e89873760e6009d843b7858f21fde3a1082"
    ),
}
# T387 (DN004 §3.6): the self-review and merge bullets now cover extra repositories.
WORKER_BEFORE = "c576bc5b9b68d6a05178ec3d09c1590b41b1065413638c2b04333a968993ef60"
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
    """Every file a Codex render writes from an instruction source: AGENTS.md, each skill and
    the worker instructions (T371 PR review thread 4)."""
    worker = rendered_worker("codex").decode("utf-8")
    orchestrate = cc.skill_bytes(cc.ORCHESTRATE_SKILL, "codex").decode("utf-8")
    texts = {
        "AGENTS.md": expand(cc.CLAUDE_MD, "codex"),
        "roles/worker.md": worker,
        **{
            f".agents/skills/{name}": cc.skill_bytes(source, "codex").decode("utf-8")
            for source, name in codex_host.SKILLS.items()
        },
    }
    for name, text in texts.items():
        assert "<!-- host:" not in text and "<!-- /host -->" not in text, name
        assert not [word for word in CLAUDE_ONLY if word in text], name
    handle = texts[".agents/skills/handle-input"]
    assert "`session_send` 把决定告诉 worker" in handle
    assert "`$orchestrate`" in texts[".agents/skills/tsw-demo"]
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


@pytest.mark.use_case("UC-CODEX-004")
def test_a_codex_workers_first_prompt_is_the_orchestrators_not_the_users() -> None:
    """PR review thread 3: the correlation tag comes before the worker instructions."""
    from tsw.machine.ask_user import is_automated  # noqa: PLC0415
    from tsw.roles import worker_prompt  # noqa: PLC0415

    instructions = rendered_worker("codex").decode("utf-8")
    for purpose in ("dispatch", "prestart"):
        prompt = worker_prompt(instructions, "T001", "a1", purpose, tag="T001-a1-worker")
        assert prompt.startswith("tsw-session: T001-a1-worker\n\n# TaskSteward worker")
        assert is_automated(prompt)
        assert is_automated(prompt.replace("\n", "\r\n"))
    # The tag alone, or the tag before the user's own words, is not the orchestrator's prompt.
    assert not is_automated("tsw-session: T001-a1-worker\n\n请改用方案 B")
    assert not is_automated("tsw-session: T001-a1-worker")
    assert not is_automated("请看 tsw-session: x\n\n# TaskSteward worker")
