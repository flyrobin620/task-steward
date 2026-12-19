"""The Copilot app host plugin's own logic (CP006–CP013, T406): its hook input as neutral events,
the calling session from ``_meta``, the slot texts, the words, the adapter's receipt check and the
wiring it installs. In-process; the app's payloads are recorded shapes (tests/fixtures/copilot).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pytest

from tests.fixtures.copilot import payload
from tsw.home import Home
from tsw.host import render
from tsw.hosts import copilot
from tsw.hosts.copilot import hooks, install, slots
from tsw.plugins import registry

pytestmark = pytest.mark.use_case("UC-HOST-015")
ROOT = Path(__file__).resolve().parents[4]
WT = "C:\\work\\wt"
# These events never reach the data directory: the codec answers them from the payload.
NO_HOME = cast("Home", None)


def test_the_plugin_registers_the_host_and_its_adapter() -> None:
    assert registry.host("copilot").name == "copilot"
    caps = registry.adapter("copilot-app")
    assert caps is not None
    found = caps.capabilities()
    assert (found.open_existing_dir, found.host_worktree, found.close_deletes_dir) == (
        False,
        True,
        True,
    )
    assert not found.move_into_dir and not found.durable_delivery and not found.prestart
    assert found.timer and not found.detach and not found.dispatch_window
    assert registry.host("copilot").capabilities().timer_marked
    assert registry.permission_names()["copilot"]["ask"] == "interactive"
    assert registry.permission_names()["copilot"]["full"] == "auto"


def test_each_tool_is_the_neutral_action_cp008_names() -> None:
    write = hooks.tool_call("create", {"path": "\\\\?\\C:\\wt\\a.py"})
    assert write.kind == "write" and write.target == "C:\\wt\\a.py"
    assert hooks.tool_call("edit", {"path": "C:\\wt\\b.py"}).kind == "write"
    # Shell, read and search tools are not hooked (decision 0008): nothing for the rules.
    for name in ("powershell", "bash", "shell", "view", "grep", "glob", "rg"):
        call = hooks.tool_call(name, {"command": "git push", "path": "C:\\x", "pattern": "x"})
        assert call.kind == "other" and call.paths == ("C:\\x",)
    start = hooks.tool_call("create_session", {"name": "t001-a1-g1", "project_id": "p"})
    assert start.kind == "start_session" and start.name == "t001-a1-g1"
    timer = hooks.tool_call("save_session_automation", {"prompt": "<scheduled-task>x"})
    assert timer.kind == "timer" and timer.prompt == "<scheduled-task>x"
    assert hooks.tool_call("save_session_automation", {"clear": True}).kind == "other"
    mcp = hooks.tool_call("tsw-whoami", {})
    assert (mcp.kind, mcp.server, mcp.mcp_tool) == ("mcp", "tsw", "whoami")
    assert hooks.tool_call("rename_branch", {"name": "x"}).kind == "other"


def test_a_patch_writes_every_file_it_names() -> None:
    patch = (
        "*** Begin Patch\n*** Update File: src/a.py\n@@\n*** Add File: C:\\elsewhere\\b.md\n"
        "+x\n*** Delete File: c.txt\n*** Update File: d.py\n*** Move to: e.py\n*** End Patch\n"
    )
    call = hooks.tool_call("apply_patch", {"input": patch}, WT)
    assert call.kind == "write"
    written = [call.target, *call.targets]
    assert written == [
        str(Path(WT) / "src/a.py"),
        "C:\\elsewhere\\b.md",
        str(Path(WT) / "c.txt"),
        str(Path(WT) / "d.py"),
        str(Path(WT) / "e.py"),
    ]
    assert hooks.tool_call("apply_patch", {"input": "nothing"}, WT).kind == "other"


def test_the_apps_wrappers_are_never_the_users_words() -> None:
    from tsw.machine.ask_user import is_automated  # noqa: PLC0415

    for name in ("peer", "idle", "automation"):
        event = hooks.CODEC.decode(
            "userPromptSubmitted", payload(f"userPromptSubmitted-{name}", home="C:\\h")
        )
        assert is_automated(event.prompt or ""), name
    first = hooks.CODEC.decode(
        "userPromptSubmitted", payload("userPromptSubmitted-first", home="C:\\h")
    )
    assert first.prompt == "开始执行待办" and not is_automated(first.prompt)
    typed = hooks.CODEC.decode(
        "userPromptSubmitted", payload("userPromptSubmitted-user", worktree=WT)
    )
    assert typed.prompt == "选 A，继续" and typed.session_id and typed.cwd == Path(WT)


def test_the_session_and_its_directory_come_from_the_input() -> None:
    event = hooks.CODEC.decode("preToolUse", payload("preToolUse-create", worktree=WT))
    assert event.session_id == "5e1f0c2a-0000-4000-8000-0000000000a1"
    assert event.cwd == Path(WT) and event.kind == "pre_tool"
    assert event.tool is not None and event.tool.target == WT + "\\notes.md"
    started = hooks.CODEC.decode(
        "sessionStart", payload("sessionStart-worker", worktree=WT, prompt="绑定 tsw-b-1")
    )
    # The first prompt reaches the core, so a binding mark in it is found (DN049 §3.3).
    assert started.kind == "session_start" and "绑定 tsw-b-1" in (started.prompt or "")
    stop = hooks.CODEC.decode("agentStop", payload("agentStop", worktree=WT))
    assert stop.kind == "stop" and not stop.stop_again


def test_outputs_are_the_apps_json() -> None:
    from tsw.guard.actions import Decision, HookEvent  # noqa: PLC0415

    hook = HookEvent(kind="pre_tool", name="preToolUse", cwd=Path())
    assert hooks.CODEC.allow("preToolUse").stdout == "{}"
    assert hooks.CODEC.encode(hook, None).stdout == "{}"
    denied = json.loads(hooks.CODEC.encode(hook, Decision("deny", "CC-B3 不行")).stdout)
    assert denied == {"permissionDecision": "deny", "permissionDecisionReason": "CC-B3 不行"}
    added = json.loads(hooks.CODEC.encode(hook, Decision("context", "提醒")).stdout)
    assert added == {"additionalContext": "提醒"}
    block = json.loads(hooks.CODEC.encode(hook, Decision("block", "继续")).stdout)
    assert block == {"decision": "block", "reason": "继续"}


def test_pre_mcp_tool_call_names_the_session_for_tsws_server_only() -> None:
    mcp_call = payload("preMcpToolCall", worktree=WT)
    mine = hooks.CODEC.local("preMcpToolCall", mcp_call, NO_HOME, {})
    assert mine is not None
    meta = json.loads(mine.stdout)["metaToUse"]
    assert meta["tsw/sessionId"] == "5e1f0c2a-0000-4000-8000-0000000000a1"
    assert meta["tsw/cwd"] == WT and meta["progressToken"] == "p1"
    other = {**payload("preMcpToolCall", worktree=WT), "serverName": "workiq"}
    found = hooks.CODEC.local("preMcpToolCall", other, NO_HOME, {})
    assert found is not None and json.loads(found.stdout) == {}
    created = payload("preToolUse-create", worktree=WT)
    assert hooks.CODEC.local("preToolUse", created, NO_HOME, {}) is None


def test_call_identity_prefers_meta_then_the_servers_environment() -> None:
    found = copilot.call_identity({}, {"tsw/sessionId": "s-1", "tsw/cwd": "\\\\?\\C:\\wt"})
    assert found is not None and found.session_id == "s-1" and found.cwd == Path("C:\\wt")
    env = {"COPILOT_AGENT_SESSION_ID": "s-2", "COPILOT_SESSION_CWD": "C:\\h"}
    from_env = copilot.call_identity(env, None)
    assert from_env is not None and from_env.session_id == "s-2"
    assert copilot.call_identity({}, {"other": 1}) is None
    assert copilot.strip_long_path("\\\\?\\UNC\\srv\\share") == "\\\\srv\\share"


def test_every_slot_of_the_shared_sources_has_copilot_text() -> None:
    sources = [
        (ROOT / "plugin" / "roles" / "worker.md").read_text(encoding="utf-8"),
        *(p.read_text(encoding="utf-8") for p in (ROOT / "tsw" / "host").glob("*_skill.md")),
    ]
    texts = slots.texts()
    assert render.missing_slots(sources, texts) == []
    used = {n for text in sources for n in render.slot_names(text)}
    assert set(texts) == used  # no text for a slot that no longer exists
    for name, text in texts.items():
        assert "mcp__ccd" not in text and "wrap_up" not in text, name
        assert "Claude app" not in text and "CronCreate" not in text, name
    with pytest.raises(ValueError, match="重复"):
        slots.parse("<!-- slot: a -->\nx\n<!-- /slot -->\n<!-- slot: a -->\ny\n<!-- /slot -->\n")


def test_the_words_are_the_apps_tools() -> None:
    words = copilot.VOCABULARY.words
    assert words["start_session"] == "create_session"
    assert words["send_message"] == "send_session_message"
    assert words["set_title"] == "rename_session"
    assert words["timer_create"] == "save_session_automation"
    assert copilot.VOCABULARY.session_markers == ("COPILOT_AGENT_SESSION_ID",)


def test_the_adapter_checks_the_receipts_worktree() -> None:
    adapter = copilot.CopilotApp()
    assert adapter.check_worktree({"path": "C:\\wt", "branch": "b"}) == []
    assert adapter.check_worktree({})
    assert adapter.check_worktree({"path": "\\\\?\\C:\\wt"})
    assert adapter.session_href("abc") == "ghapp://sessions/abc"


def test_every_hook_falls_back_to_allow_without_python() -> None:
    config = install.hooks_config(Path("C:\\home"), "C:\\py\\python.exe", Path("C:\\co"))
    assert set(config["hooks"]) == set(install.HOOK_EVENTS)
    for event, entries in config["hooks"].items():
        line = entries[0]["powershell"]
        assert f"guard {event} --host copilot" in line
        assert "catch { [Console]::Out.Write('{}') }; exit 0" in line
        assert "$env:TSW_HOME = 'C:\\home'" in line
        assert entries[0]["timeoutSec"] == install.HOOK_TIMEOUT_SECONDS
    # Hooks tsw has nothing to say about skip Python altogether; preMcpToolCall is no longer
    # registered after Desktop App 1.8.0 verified per-session MCP process env (CP012 §2.1).
    assert "workiq-fetch" in config["hooks"]["postToolUse"][0]["powershell"]
    assert "preMcpToolCall" not in config["hooks"]
    assert '"serverName"' in install.powershell_line("preMcpToolCall", Path("C:\\home"), "py.exe")
    # Native matchers are on by default after the Desktop App 1.8.0 probe (CP008 §5); passing
    # native_matcher=False omits them while keeping the PowerShell filter and wiring identical.
    assert config["hooks"]["preToolUse"][0]["matcher"] == (
        "create|edit|str_replace_editor|write|apply_patch|create_session|"
        "save_session_automation|ask_user|answer_session_input|create_pull_request"
    )
    assert config["hooks"]["postToolUse"][0]["matcher"] == "workiq-fetch|ask_user"
    assert "toolCalls" in config["hooks"]["preToolUse"][0]["powershell"]
    unfiltered = ("sessionStart", "userPromptSubmitted", "agentStop")
    assert all("matcher" not in config["hooks"][event][0] for event in unfiltered)
    without_matcher = install.hooks_config(
        Path("C:\\home"), "C:\\py\\python.exe", Path("C:\\co"), native_matcher=False
    )
    assert all("matcher" not in entries[0] for entries in without_matcher["hooks"].values())
    for event in install.MATCHERS:
        assert config["hooks"][event][0]["matcher"] == install.MATCHERS[event]
        assert config["hooks"][event][0]["comment"] == install.COMMENT
        assert without_matcher["hooks"][event][0]["comment"] == install.COMMENT_NO_MATCHER
        stripped = {
            k: v for k, v in config["hooks"][event][0].items() if k not in ("matcher", "comment")
        }
        stripped_off = {
            k: v for k, v in without_matcher["hooks"][event][0].items() if k != "comment"
        }
        assert stripped == stripped_off


@pytest.mark.parametrize(
    ("body", "goes_on"),
    [
        *(({"toolName": name, "toolArgs": {}}, True) for name in install.PRE_TOOL_TOOLS),
        # A batch has no top-level toolName: each call is decided in Python.
        ({"toolCalls": [{"id": "1", "name": "view", "args": {}}]}, True),
        *(
            ({"toolName": name, "toolArgs": {}}, False)
            for name in ("view", "grep", "glob", "rg", "powershell", "bash", "tsw-whoami")
        ),
        # A name that only starts like a hooked tool is not one (the matcher is a full match).
        ({"toolName": "create_session_x", "toolArgs": {}}, False),
        ({"toolName": "view", "toolArgs": {"path": "create"}}, False),
    ],
)
def test_pre_tool_use_skips_python_for_unhooked_tools_even_without_matcher(
    body: dict[str, Any], goes_on: bool
) -> None:
    """A runtime that ignores ``matcher`` still starts no Python for read, search, shell or MCP
    calls: the PowerShell line's filter is the same list (CP008 §5)."""
    text = json.dumps({"sessionId": "s", "cwd": "C:/h", **body})
    # PowerShell's -match is a case-insensitive search, like re.search with IGNORECASE.
    found = re.search(install.HOOK_FILTERS["preToolUse"], text, re.IGNORECASE) is not None
    assert found is goes_on
    compact = json.dumps({"sessionId": "s", **body}, separators=(",", ":"))
    assert (re.search(install.HOOK_FILTERS["preToolUse"], compact, re.I) is not None) is goes_on
    server = install.mcp_server(Path("C:\\home"), "py.exe", Path("C:\\co"))
    assert server["env"] == {"TSW_HOST": "copilot", "TSW_REPO": "C:\\co", "TSW_HOME": "C:\\home"}
    assert server["args"][-1] == "mcp"


def test_the_settings_diff_names_what_the_install_would_write() -> None:
    values = {"TSW_HOME": "C:\\home", "TSW_PYTHON": "py.exe"}
    # Each change as the setup screens show it: ``key：before → after`` (review of PR #140).
    assert install.settings_diff({}, values, ()) == [
        {"key": "hooks/task-steward.json", "before": "missing", "after": "current"},
        {"key": "mcp-config.json#mcpServers.tsw", "before": "missing", "after": "current"},
    ]
    current = {
        "hooks": install.hooks_config(Path("C:\\home"), "py.exe"),
        "mcpServers": {"tsw": install.mcp_server(Path("C:\\home"), "py.exe")},
    }
    assert install.settings_diff(current, values, ()) == []
    assert install.plugin_actions({}, Path()) == []
    assert install.user_auto_rules({}) == []


def test_post_tool_use_hands_the_core_the_arguments_and_the_result_text() -> None:
    from tsw.machine import routine  # noqa: PLC0415

    body = {
        "sessionId": "s-1",
        "cwd": "C:/h",
        "toolName": "workiq-fetch",
        "toolArgs": {"entityUrls": ["/me/chats/48:notes/messages?$top=5"]},
        "toolResult": {"textResultForLlm": '{"value": []}', "resultType": "success"},
    }
    event = hooks.CODEC.decode("postToolUse", body)
    assert routine.capture_key(event.raw.get("tool_input")) is not None
    assert routine.tool_text(event.tool_response) == '{"value": []}'


def test_a_successor_names_its_project_for_cc_b9() -> None:
    # The successor's target is its project, which CC-B9 checks against control.host_project
    # (CP008 §5, F-T406-8); the creator's folder no longer stands in for it.
    folder = hooks.tool_call("create_session", {"name": "tsw-main-1", "project_id": "p"}, "C:/h")
    assert (folder.cwd, folder.project) == ("", "p")
    worktree = hooks.tool_call(
        "create_session", {"name": "x", "project_id": "p", "workspace_type": "worktree"}, "C:/h"
    )
    assert (worktree.cwd, worktree.project) == ("p", None)
    # Any other name in the folder project must be recorded first (CC-B9).
    other = hooks.tool_call("create_session", {"name": "x", "project_id": "p"}, "C:/h")
    assert other.cwd == "p"


def test_the_wiring_runs_the_checkout_it_is_given() -> None:
    build = Path("C:/run/build")
    line = install.hooks_config(Path("C:/home"), "py.exe", build)["hooks"]["preToolUse"][0]
    assert str(build / "plugin" / "bin" / "tsw_launch.py") in line["powershell"]
    assert install.mcp_server(Path("C:/home"), "py.exe", build)["env"]["TSW_REPO"] == str(build)


def test_an_autopilot_continuation_is_not_the_users_words() -> None:
    from tsw.machine.ask_user import is_automated  # noqa: PLC0415

    nudge = (
        "You have not yet marked the task as complete using the task_complete tool. If you "
        "were planning changes the user asked for, stop planning and start implementing."
    )
    event = hooks.CODEC.decode("userPromptSubmitted", {"sessionId": "s", "prompt": nudge})
    assert is_automated(event.prompt or "")


@pytest.mark.parametrize("slot", ["orchestrate-11", "orchestrate-13"])
def test_sessions_use_the_recorded_interactive_launch_options(slot: str) -> None:
    text = slots.texts()[slot]
    assert 'kickoff.mode: "interactive"' in text
    assert "data.launch_options" in text and "kickoff.reasoning_effort" in text
    assert "permission_mode" not in text and '"autopilot"' not in text


def test_launch_options_request_effort_without_overriding_permissions_or_context() -> None:
    launch = copilot.COPILOT_APP.launch_options
    assert launch is not None
    assert launch("gpt-6.1-sol", "xhigh") == {
        "mode": "interactive",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "xhigh",
    }


def test_the_apps_blocks_around_a_typed_message_are_not_the_users_words() -> None:
    prompt = (
        "只要 int\n\n<system_notification>\n<copilot_pr_assessment_preference>\nThe Agent "
        "assessment setting is turned off.\n</copilot_pr_assessment_preference>\n"
        "</system_notification>"
    )
    event = hooks.CODEC.decode("userPromptSubmitted", {"sessionId": "s", "prompt": prompt})
    assert event.prompt == "只要 int"
    dated = "<current_datetime>2026-12-06T16:36:34+08:00</current_datetime>\n\n验收 T001"
    assert hooks.user_prompt(dated) == "验收 T001"


def test_native_questions_block_only_the_main_session_not_the_worker(home: Home) -> None:
    from tsw.guard.rules import Rules  # noqa: PLC0415
    from tsw.host.identity import Identity  # noqa: PLC0415

    rules = Rules(home, {}, registry.host("copilot"))
    main = Identity("orchestrator", "main", home.root)
    worker = Identity("worker", "worker", home.root, phase="live")
    rules.hook = hooks.CODEC.decode("preToolUse", {"toolName": "ask_user", "cwd": str(home.root)})
    refusal = rules.on_pre_tool(main)
    assert refusal and refusal.kind == "deny" and "CC-B15" in refusal.text
    assert "普通回复" in refusal.text and "结束本轮" in refusal.text
    assert rules.on_pre_tool(worker) is None
    rules.hook = hooks.CODEC.decode(
        "preToolUse", {"toolName": "tsw-ask_user", "cwd": str(home.root)}
    )
    assert rules.on_pre_tool(main) is None


def test_ask_user_post_tool_result_distinguishes_accept_decline_cancel() -> None:
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User responded: Option A"}
    ) == ("accept", "Option A")
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User responded: a, c"}
    ) == ("accept", "a, c")
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User selected: 确认合并"}
    ) == ("accept", "确认合并")
    assert hooks.parse_ask_user_result(
        {
            "resultType": "success",
            "textResultForLlm": "The user is not available to respond and will review later.",
        }
    ) == ("decline", None)
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User cancelled the request."}
    ) == ("cancel", None)
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User skipped question"}
    ) == ("cancel", None)
    assert hooks.parse_ask_user_result(
        {"resultType": "success", "textResultForLlm": "User responded:   "}
    ) == ("other", None)
    assert hooks.parse_ask_user_result(
        {"resultType": "failure", "textResultForLlm": "User responded: Option A"}
    ) == ("other", None)
    # Telemetry action overrides even if text looks like an answer.
    assert hooks.parse_ask_user_result(
        {
            "resultType": "success",
            "textResultForLlm": "User responded: Option A",
            "toolTelemetry": {"properties": {"elicitation_action": "cancel"}},
        }
    ) == ("cancel", None)


def test_ask_user_and_answer_session_input_map_to_neutral_actions() -> None:
    pre = hooks.tool_call("ask_user", {"message": "Pick"})
    assert pre.kind == "ask_user" and pre.ask_outcome is None
    mcp = hooks.tool_call("tsw-ask_user", {"task_id": "T1", "question": "Pick"})
    assert mcp.kind == "mcp" and mcp.server == "tsw" and mcp.mcp_tool == "ask_user"
    peer = hooks.tool_call("answer_session_input", {"project_session_id": "s1", "answer": "A"})
    assert peer.kind == "answer_peer_input"
    post = hooks.CODEC.decode(
        "postToolUse",
        {
            "sessionId": "s-1",
            "cwd": "C:/h",
            "toolCallId": "call_123",
            "toolName": "ask_user",
            "toolArgs": {"message": "Q1"},
            "toolResult": {"resultType": "success", "textResultForLlm": "User responded: 选 A"},
        },
    )
    assert post.tool is not None
    assert (post.tool.kind, post.tool.ask_outcome, post.tool.ask_text, post.tool.tool_call_id) == (
        "ask_user",
        "accept",
        "选 A",
        "call_123",
    )
    line = install.hooks_config(Path("C:\\home"), "py.exe")["hooks"]["postToolUse"][0]["powershell"]
    assert "ask_user" in line and "workiq-fetch" in line
    # A block in the middle of the user's words stays.
    middle = "前 <system_reminder>x</system_reminder> 后"
    assert hooks.user_prompt(middle) == middle


def test_session_titles_are_not_renamed_across_sessions() -> None:
    texts = slots.texts()
    assert "以 `name` 作为标题" in texts["orchestrate-17"]
    assert "只能改当前会话" in texts["orchestrate-18"]
    # The worker renames itself when the main session asks (the app renames no peer).
    assert (
        "[TaskSteward 改名]" in texts["orchestrate-18"]
        and "[TaskSteward 改名]" in texts["worker-1"]
    )
    assert "session_title" in texts["orchestrate-11"]
    # The worker names itself at the start even when the main session's message did not say.
    assert "任务书“标题”一行" in texts["worker-1"]


def test_the_apps_message_source_reference_is_not_the_users_words() -> None:
    raw = (
        "只要 int\n\n<system_notification>\nnotice\n</system_notification>\n\n"
        '<app_user_message_source_json>\n{"id":"1fbd","revision":1}\n'
        "</app_user_message_source_json>\nThis reference identifies this direct user message. "
        "To quote it, use relay_user_message where available."
    )
    assert hooks.user_prompt(raw) == "只要 int"
    only = (
        '验收 T001\n\n<app_user_message_source_json>\n{"id":"x"}\n</app_user_message_source_json>'
    )
    assert hooks.user_prompt(only) == "验收 T001"


def test_native_matcher_env_flows_through_reference_wiring_state_diff_and_manual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native matcher is on by default (CP008 §5); TSW_COPILOT_NATIVE_MATCHER=0 persists an
    explicit rollback across desktop sessions without that env var and same-commit setup
    install (F1/F17), while an older PR #168 reference copy without the rollback marker upgrades
    cleanly to native matchers; child_env preserves the variable for live probes (F18)."""
    from tools.checks import repo as repo_checks  # noqa: PLC0415

    monkeypatch.delenv(install.NATIVE_MATCHER_ENV, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    copilot_home = tmp_path / "copilot"
    backups = tmp_path / "backups"
    base_env = {"COPILOT_HOME": str(copilot_home)}
    off_env = {**base_env, install.NATIVE_MATCHER_ENV: "0"}
    on_env = {**base_env, install.NATIVE_MATCHER_ENV: "1"}
    python = "py.exe"
    values = {"TSW_HOME": str(home), "TSW_PYTHON": python}

    # Older PR #168 reference copy (no matcher, standard COMMENT) upgrades automatically to True.
    legacy = install.hooks_config(home, python, native_matcher=False)
    for event in install.MATCHERS:
        legacy["hooks"][event][0]["comment"] = install.COMMENT
    (home / install.REF_HOOKS).parent.mkdir(parents=True, exist_ok=True)
    (home / install.REF_HOOKS).write_text(json.dumps(legacy), encoding="utf-8")
    assert install.native_matcher_for(home, base_env) is True

    # Default on: write_reference, write_wiring, wiring_state, read_settings/settings_diff agree.
    install.write_reference(home, base_env)
    ref_on = json.loads((home / install.REF_HOOKS).read_text(encoding="utf-8"))
    assert ref_on["hooks"]["preToolUse"][0]["matcher"] == install.MATCHERS["preToolUse"]
    assert ref_on["hooks"]["postToolUse"][0]["matcher"] == install.MATCHERS["postToolUse"]
    install.write_wiring(base_env, home, python)
    assert install.wiring_state(base_env, home, python)["diff"] == []
    assert install.session_hint(base_env) is None
    data_on, _ = install.read_settings(base_env)
    assert data_on is not None and install.settings_diff(data_on, values, ()) == []
    assert install.MATCHERS["preToolUse"] in install.manual_settings_text(values, ())

    # Same-commit setup install rollback (1 -> 0): apply_user_settings updates wiring AND syncs
    # REF_HOOKS so a desktop session without the env var sees no drift and render keeps it off.
    assert install.wiring_state(off_env, home, python)["diff"][0]["key"] == "hooks"
    data_drift, _ = install.read_settings(off_env)
    assert data_drift is not None and install.settings_diff(data_drift, values, ()) != []

    install.apply_user_settings(off_env, values, (), backups)
    ref_off = json.loads((home / install.REF_HOOKS).read_text(encoding="utf-8"))
    assert "matcher" not in ref_off["hooks"]["preToolUse"][0]
    assert ref_off["hooks"]["preToolUse"][0]["comment"] == install.COMMENT_NO_MATCHER
    assert install.wiring_state(off_env, home, python)["diff"] == []
    # Desktop session without TSW_COPILOT_NATIVE_MATCHER inherits the explicit rollback!
    assert install.wiring_state(base_env, home, python)["diff"] == []
    assert install.session_hint(base_env) is None
    data_desktop_off, _ = install.read_settings(base_env)
    assert (
        data_desktop_off is not None and install.settings_diff(data_desktop_off, values, ()) == []
    )
    assert '"matcher"' not in install.manual_settings_text(values, ())
    install.write_reference(home, base_env)
    ref_still_off = json.loads((home / install.REF_HOOKS).read_text(encoding="utf-8"))
    assert "matcher" not in ref_still_off["hooks"]["preToolUse"][0]

    # Explicit 1 (0 -> 1) via same-commit setup install re-enables and syncs REF_HOOKS back to on.
    assert install.wiring_state(on_env, home, python)["diff"][0]["key"] == "hooks"
    install.apply_user_settings(on_env, values, (), backups)
    assert install.wiring_state(base_env, home, python)["diff"] == []
    assert install.session_hint(base_env) is None
    ref_back_on = json.loads((home / install.REF_HOOKS).read_text(encoding="utf-8"))
    assert ref_back_on["hooks"]["preToolUse"][0]["matcher"] == install.MATCHERS["preToolUse"]

    # F18: shared child_env preserves TSW_COPILOT_NATIVE_MATCHER for live probe drivers.
    monkeypatch.setenv(install.NATIVE_MATCHER_ENV, "0")
    assert repo_checks.child_env().get(install.NATIVE_MATCHER_ENV) == "0"


def test_copilot_decode_preserves_lowercase_and_forward_slash_unc_paths() -> None:
    """F9: strip_long_path delegates to strip_win_extended_prefix for lowercase and slash UNC."""
    lower_unc = r"\\?\unc\server\share\ledger\x.json"
    slash_unc = "//?/UNC/server/share/ledger/y.json"
    for raw, expected in (
        (lower_unc, r"\\server\share\ledger\x.json"),
        (slash_unc, "//server/share/ledger/y.json"),
    ):
        ev = hooks.CODEC.decode(
            "preToolUse",
            {"sessionId": "s", "cwd": raw, "toolName": "edit", "toolArgs": {"path": raw}},
        )
        assert ev.tool is not None and ev.tool.target == expected
        assert str(ev.cwd) == str(Path(expected))
        assert Path(expected).is_absolute()

    patch = (
        f"*** Begin Patch\n*** Update File: {lower_unc}\n*** Move to: {slash_unc}\n*** End Patch\n"
    )
    ev_patch = hooks.CODEC.decode(
        "preToolUse",
        {"sessionId": "s", "cwd": "C:/h", "toolName": "apply_patch", "toolArgs": {"input": patch}},
    )
    assert ev_patch.tool is not None
    all_targets = (ev_patch.tool.target, *ev_patch.tool.targets)
    assert all_targets == (
        str(Path(r"\\server\share\ledger\x.json")),
        str(Path("//server/share/ledger/y.json")),
    )
    assert all(t is not None and Path(t).is_absolute() for t in all_targets)


def test_the_hosts_defaults_list_every_reviewer_setup_may_offer() -> None:
    from tsw.setup import questions  # noqa: PLC0415

    sessions = copilot.Copilot().default_config()["plugins"]["sessions"]
    assert {r for r in questions.implemented_reviewers() if r != "none"} <= set(sessions)


def test_a_claude_code_path_is_not_taken_for_the_app(tmp_path: Path) -> None:
    claude = tmp_path / "claude.exe"
    claude.write_bytes(b"")
    env = {"PATH": "", "LOCALAPPDATA": str(tmp_path / "none")}
    # setup.ps1 passes the Claude Code it found as --claude, whatever the host.
    assert install.find_claude(env, str(claude)) is None
    app = tmp_path / "github.exe"
    app.write_bytes(b"")
    assert install.find_claude(env, str(app)) == str(app)


def test_the_render_names_no_spare_session_and_gives_powershell_account_steps() -> None:
    from tsw.hosts.copilot import integration  # noqa: PLC0415

    text = integration.render_skill("orchestrate_skill.md").decode("utf-8")
    assert "认领一个备用会话（DN038" not in text and "[备用] S<n>”改为基准标题" not in text
    gh = integration.render_skill("gh_account_skill.md").decode("utf-8")
    assert "PowerShell" in gh.split("```bash", 1)[0]
    assert "Remove-Item Env:GH_TOKEN" in gh and "不运行原命令" in gh


def test_file_links_use_stage_file_and_two_direct_links() -> None:
    # CP029 §2 (T439): stage_file syncs into the session files/ folder for left-click opening in
    # Copilot app and returns the local absolute path for workdeck's manifest.files rewrite.
    texts = slots.texts()
    links = texts["worker-2"]
    assert "stage_file" in links and "CP029 §2" in links
    assert "每个文件一行、两个均可左键直开的链接" in links
    assert "[workdeck]" in links and "自动镜像到执行目录顶层" in links
    assert "publish_chat_update" in links and "不用 App" in links
    # The T424 Dashboard http link / right-click Open link instruction is retired.
    assert "http://127.0.0.1:47800" not in links
    assert "右键选 Open link" not in links
    assert "tsw dashboard status --json --home <数据目录>" not in links
    # Worker PR and rename rules (CP008 CC-B14, CP013).
    assert "create_pull_request" in texts["worker-3"] and "CC-B14" in texts["worker-3"]
    assert "gh pr create" in texts["worker-3"]
    assert "force: true" in texts["worker-1"]
    assert "force: true" in texts["orchestrate-11"]
    assert "force 为 true" in texts["orchestrate-18"]


def test_the_main_sessions_agents_md_uses_stage_file_links(tmp_path: Path) -> None:
    from tsw.hosts.copilot import integration  # noqa: PLC0415

    text = integration.agents_md_text(Home(tmp_path))
    assert "stage_file" in text and "CP029 §2" in text
    assert "[T001-a1/result.md](T001-a1/result.md)" in text
    assert "files/<任务>-<attempt>/" in text and "files/work-<任务>-<attempt>/" in text
    assert "runs/T001/a1/result.md" in text and "publish_chat_update" in text
    assert "http://127.0.0.1:47800" not in text
    assert "右键选 Open link" not in text


def test_orchestrator_namespace_maps_runs_work_and_legacy_paths(tmp_path: Path) -> None:
    from tsw.errors import TswError  # noqa: PLC0415
    from tsw.host.stage_file import orchestrator_namespace  # noqa: PLC0415

    home = Home(tmp_path)
    cases = [
        (tmp_path / "runs" / "T001" / "a1" / "result.md", Path("T001-a1")),
        (tmp_path / "runs" / "T001" / "a1" / "sub" / "note.md", Path("T001-a1") / "sub"),
        (tmp_path / "runs" / "index.md", Path("runs")),
        (tmp_path / "work" / "T001" / "a1" / "doc.md", Path("work-T001-a1")),
        (tmp_path / "work" / "T001" / "a1" / "nested" / "doc.md", Path("work-T001-a1") / "nested"),
        (tmp_path / "work" / "scratch.md", Path("work")),
        (
            tmp_path / "legacy" / "orchestrator-agent" / "runs" / "T009" / "result.md",
            Path("legacy") / "orchestrator-agent" / "runs" / "T009",
        ),
    ]
    for src, expected in cases:
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("ok", encoding="utf-8")
        assert orchestrator_namespace(home, src) == expected

    outside = tmp_path / "other" / "note.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("no", encoding="utf-8")
    with pytest.raises(TswError):
        orchestrator_namespace(home, outside)

    # Leading/trailing whitespace in source directory segments must be rejected rather than
    # silently merged with the trimmed sibling directory name.
    padded = tmp_path / "work" / "T001" / "a1" / " Draft" / "result.md"
    padded.parent.mkdir(parents=True, exist_ok=True)
    padded.write_text("padded", encoding="utf-8")
    with pytest.raises(TswError):
        orchestrator_namespace(home, padded)


def test_session_files_dir_and_create_pr_tool_mapping(tmp_path: Path) -> None:
    from tsw.errors import TswError  # noqa: PLC0415
    from tsw.host.stage_file import extract_relative_assets, validate_dest_name  # noqa: PLC0415

    host = registry.host("copilot")
    assert host.capabilities().session_files is True
    assert registry.host("claude-code").capabilities().session_files is False
    assert registry.host("claude-code").session_files_dir("s-1", {}) is None

    env = {"COPILOT_HOME": str(tmp_path / "cp")}
    expected = tmp_path / "cp" / "session-state" / "abc-123" / "files"
    assert host.session_files_dir("abc-123", env) == expected
    for bad in ("", None, "..", ".", "../other", "a/b", "a\\b", "c:x", ".hidden", "bad id"):
        assert host.session_files_dir(bad, env) is None

    pr_call = hooks.tool_call("create_pull_request", {"title": "fix: demo"})
    assert pr_call.kind == "create_pr" and pr_call.writes

    # Asset extraction ignores external URLs, anchors, absolute paths and data URIs.
    md = (
        "![ok](img/a.png) ![ang](<pics/b c.svg>) ![ext](https://example.com/x.png) "
        "![data](data:image/png;base64,AA) ![abs](/root.png) "
        '<img src="shots/s1.webp?v=1#h"> <link rel="stylesheet" href="style.css">'
    )
    assert extract_relative_assets(md) == [
        "img/a.png",
        "pics/b c.svg",
        "shots/s1.webp",
        "style.css",
    ]
    assert validate_dest_name("result.md") == "result.md"
    for bad_name in ("", ".", "..", ".secret", "a/b.md", "a\\b.md", "C:a.md", "CON.md"):
        with pytest.raises(TswError):
            validate_dest_name(bad_name)

    # F2: Windows drive/directory case differences stay accepted by is_safe_subpath.
    import os as _os  # noqa: PLC0415

    from tsw.host.stage_file import is_safe_subpath  # noqa: PLC0415

    sub = tmp_path / "CaseRoot" / "Sub"
    sub.mkdir(parents=True)
    target = sub / "note.md"
    target.write_text("hi", encoding="utf-8")
    assert is_safe_subpath(target, tmp_path / "CaseRoot")
    if _os.name == "nt":
        swapped = Path(str(target).swapcase())
        assert is_safe_subpath(swapped, tmp_path / "CaseRoot")


def test_stage_file_write_retries_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F3: Windows readers can transiently lock an existing target; _safe_write_bytes retries.
    from tsw.host.stage_file import _safe_write_bytes  # noqa: PLC0415

    dest = tmp_path / "files" / "report.md"
    dest.parent.mkdir()
    dest.write_bytes(b"v1")
    real_replace = Path.replace
    attempts = 0

    def flaky_replace(self: Path, target: Path) -> Path:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise PermissionError("transient lock")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    _safe_write_bytes(dest, dest.parent, b"v2")
    assert attempts == 3
    assert dest.read_bytes() == b"v2"
    assert [p.name for p in dest.parent.iterdir()] == ["report.md"]
