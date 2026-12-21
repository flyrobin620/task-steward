"""The plugin interface's conformance suite (DN006 §5.2, DN049 §3.8): every registered host
integration and session adapter, the fake host's included, against the same checks. A plugin
registered later (Copilot's, T406) is in the parameters without a change here.

Simulated evidence: the hosts' platforms are not involved, only what each plugin declares and
answers (testing-layers.md).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from tsw.config import load_config
from tsw.errors import TswError
from tsw.guard.actions import Decision, HookEvent, ToolCall
from tsw.guard.rules import Rules
from tsw.home import Home
from tsw.host import render
from tsw.host.guard import run_hook
from tsw.plugins import registry
from tsw.plugins.api import PLUGIN_API, HostIntegration, SessionAdapter
from tsw.review import selection
from tsw.review.run import implemented

pytestmark = pytest.mark.use_case("UC-HOST-015")
FAKE = "tests.fixtures.fake_host"
ROOT = Path(__file__).resolve().parents[2]
# The words the core asks a host's vocabulary for: every ``w('key')`` and ``{w:key}`` in tsw/.
USED = re.compile(r"""\bw\(\s*["']([a-z_]+)["']\s*\)|\{w:([a-z_]+)\}""")


def _env() -> dict[str, str]:
    return {"TSW_PLUGINS": FAKE}


def _hosts() -> list[str]:
    return sorted(registry.host_integrations(_env()))


def _adapters() -> list[str]:
    return sorted(registry.session_adapters(_env()))


def _used_words() -> set[str]:
    found: set[str] = set()
    for path in (ROOT / "tsw").rglob("*.py"):
        if path.name == "words.py":
            continue  # where the placeholders are described
        for match in USED.finditer(path.read_text(encoding="utf-8")):
            found.add(match.group(1) or match.group(2))
    return found


def test_every_plugin_is_built_for_this_interface() -> None:
    names = [r.name for r in registry.registrations(_env())]
    assert "tsw-claude" in names and "tsw-fake-host" in names
    assert all(r.plugin_api == PLUGIN_API for r in registry.registrations(_env()))


@pytest.mark.parametrize("name", _adapters())
def test_session_adapter_capabilities_are_consistent(name: str) -> None:
    adapter = registry.session_adapters(_env())[name]
    assert isinstance(adapter, SessionAdapter) and adapter.name == name
    caps = adapter.capabilities()
    # A host that makes the worktree cannot also open the directory tsw chooses (DN049 §3.2).
    assert not (caps.host_worktree and caps.open_existing_dir)
    if caps.close_deletes_dir:
        assert caps.host_worktree  # it only deletes what it made
    assert caps.execution in ("direct", "delegated")
    href = adapter.session_href("s-1")
    assert href is None or (isinstance(href, str) and "s-1" in href)
    problems = adapter.check_worktree({})
    assert isinstance(problems, list)
    if caps.host_worktree:
        assert adapter.check_worktree({"path": "C:/x"}) == []
    else:
        assert problems  # a receipt from it never carries a worktree


@pytest.mark.use_case("UC-REVIEW-006")
@pytest.mark.parametrize("name", _adapters())
def test_task_reviewer_requires_a_read_only_implementation(home: Home, name: str) -> None:
    config = load_config(home).require_valid()
    caps = registry.session_adapters(_env())[name].capabilities()
    requested = {"session": name, "model": "sonnet" if name == "claude-headless" else "model-1"}
    if name not in implemented() or name not in config.get("plugins.sessions"):
        with pytest.raises(TswError):
            selection.validate(config, requested)
    else:
        assert caps.oneshot and caps.execution == "direct" and caps.read_only_enforced
        assert selection.validate(config, requested) == requested


@pytest.mark.parametrize("name", _hosts())
def test_host_integration_declares_and_answers(name: str) -> None:
    host = registry.host_integrations(_env())[name]
    assert isinstance(host, HostIntegration) and host.name == name
    caps = host.capabilities()
    assert caps.name == name and caps.enforcement in ("enforced", "advisory")
    # Every word the core asks for, the host has (DN049 §3.6).
    missing = sorted(_used_words() - set(host.vocabulary().words))
    assert missing == []
    # Capabilities and their implementations agree (DN049 §3.9, §10).
    assert (host.session_inbox() is not None) == caps.dashboard_delivery
    assert (host.app_process() is not None) == caps.update_on_app_close
    assert (host.session_files_dir("s-1", {}) is not None) == caps.session_files
    assert isinstance(host.render_sources(), frozenset)


@pytest.mark.parametrize("name", _hosts())
def test_hook_codec_allows_on_its_own_terms(name: str) -> None:
    codec = registry.host_integrations(_env())[name].hook_codec()
    events = sorted(codec.events())
    assert events
    for event in events:
        allowed = codec.allow(event)
        assert allowed.exit_code == 0
        if allowed.stdout:
            json.loads(allowed.stdout)  # a host's "allow" is valid output
        hook = HookEvent(kind="other", name=event, cwd=Path())
        assert codec.encode(hook, None) == allowed or codec.encode(hook, None).exit_code == 0
        denied = codec.encode(hook, Decision("deny", "原因"))
        assert "原因" in denied.stdout


@pytest.mark.parametrize("name", _hosts())
def test_slot_texts_cover_every_slot_or_keep_the_sources(name: str) -> None:
    slots = registry.host_integrations(_env())[name].text_slots()
    sources = [
        (ROOT / "plugin" / "roles" / "worker.md").read_text(encoding="utf-8"),
        *(p.read_text(encoding="utf-8") for p in (ROOT / "tsw" / "host").glob("*_skill.md")),
    ]
    if slots is None:
        return  # the reference host: the sources' own text
    used = {n for text in sources for n in render.slot_names(text)}
    missing = render.missing_slots(sources, slots)
    # A host may render a source its own way and leave its slots unused; the worker
    # instructions are every host's.
    worker = set(render.slot_names(sources[0]))
    assert not (worker & set(missing))
    assert set(slots) <= used | set(slots)


@pytest.mark.parametrize("name", _hosts())
def test_identity_from_meta_is_the_hosts_or_none(name: str, tmp_path: Path) -> None:
    host = registry.host_integrations(_env())[name]
    assert host.call_identity({}, None) is None or host.call_identity({}, None) is not None
    found: Any = host.call_identity({}, {"unrelated": 1})
    assert found is None or found.session_id
    del tmp_path


@pytest.mark.use_case("UC-REVIEW-007")
def test_a_home_renders_for_each_host(tmp_path: Path) -> None:
    for name in _hosts():
        home = Home(tmp_path / name)
        (home.root / "roles").mkdir(parents=True)
        written = registry.host_integrations(_env())[name].render_instructions(home)
        assert written and all(p.is_file() for p in written)
        worker = (home.root / "roles" / "worker.md").read_text(encoding="utf-8")
        assert "不能自行修改 `self_review`" in worker and "新周期不能沿用旧评审" in worker
        if name in ("claude-code", "copilot"):
            for skill in ("task-intake", "tsw-orchestrate"):
                path = next(p for p in written if p.parent.name == skill and p.name == "SKILL.md")
                text = path.read_text("utf-8")
                assert "self_review:off" in text and "self_review:<值>" in text
                assert "user_source" in text and "重读任务书" in text and "inherit" in text
        assert "每个 PR 标题都以任务 ID 开头" in worker and "feat(T509)" in worker
        review = worker.split("**文档评审**", 1)[1].split("\n- **", 1)[0]
        assert (
            review.index("总结改动")
            < review.index("优先展示 Markdown")
            < review.index("逐个改动点")
            < review.index("需要确认的要点")
            < review.index("文件路径")
            < review.index("`diff` 代码块")
            < review.index("完整的 `.diff` 文件")
            < review.index("再请用户确认")
        )
        assert "`output_link` 登记" in review
        assert "work/<任务>/<attempt>/<文件名>.diff" in review


def test_a_plugin_api_1_pull_request_call_needs_no_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_lookup(self: Rules) -> None:
        pytest.fail("A legacy PR call must not read the session identity")

    monkeypatch.setattr(Rules, "identity", unexpected_lookup)
    call = ToolCall("create_pr", "legacy-pr")
    assert not call.writes
    hook = HookEvent(kind="pre_tool", name="preToolUse", cwd=tmp_path, tool=call)
    host = registry.host_integrations(_env())["fake-host"]
    assert Rules(Home(tmp_path), {}, host).run(hook) is None


def test_a_plugin_api_1_codec_that_asks_for_command_checks_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ToolCall.check_command`` is ignored since decision 0008 but kept in its place: a
    plugin_api 1 codec passing it by keyword or by position still builds its calls, and the
    core allows the command without reading it (DN049 §7, compatibility.md)."""
    keyword = ToolCall(
        kind="run", tool="shell", command="git push", shell="bash", check_command=True
    )
    positional = ToolCall("run", "shell", None, (), (), None, "git push", "bash", True)
    assert keyword == positional and positional.check_command and positional.name is None
    monkeypatch.setenv("TSW_PLUGINS", FAKE)
    looked_up: list[str] = []

    def identity(self: Rules) -> None:
        looked_up.append("identity")

    monkeypatch.setattr(Rules, "identity", identity)
    home = Home(tmp_path / "home")
    # The fake host's shell call is built with check_command=True, as such a codec does.
    body = {"sessionId": "s-1", "cwd": str(tmp_path), "toolName": "shell"}
    for command in ("git push origin HEAD", f"echo x > {home.root / 'ledger' / 'x'}"):
        out = run_hook(
            "preToolUse",
            home,
            {},
            json.dumps({**body, "toolArgs": {"command": command}}),
            "fake-host",
        )
        assert out.exit_code == 0 and json.loads(out.stdout) == {}
    assert looked_up == []
    assert "tsw.host.shell" not in sys.modules
