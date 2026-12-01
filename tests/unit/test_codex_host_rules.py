"""Codex as the main host: configuration rules, capabilities, permissions and the hook inputs
(CX006 §4, §6)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tsw.config import CONFIG_FILE, load_config
from tsw.home import Home
from tsw.host.codex_host import CAPABILITIES, plugin_files
from tsw.host.codex_threads import config_args
from tsw.host.guard import host_env, patch_paths, touches_secret
from tsw.host.identity import HOST_ENV, SESSION_ENV
from tsw.plugins.catalog import (
    CODEX_APPROVALS,
    HOST_ENFORCEMENT,
    HOST_INTEGRATIONS,
    PERMISSION_NAMES,
    SESSIONS,
)

CODEX = {
    "plugins": {"host_integration": "codex"},
    "roles": {
        "orchestrator": {"session": "codex-app-server"},
        "worker": {"session": "codex-app-server"},
    },
    "routine": {"enabled": False},
}


def problems(home: Home, config: dict[str, Any]) -> list[str]:
    path = home.root / CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, **config}), encoding="utf-8")
    return load_config(home).problems


@pytest.mark.use_case("UC-CODEX-002")
def test_codex_is_a_host_with_an_interactive_direct_worker_adapter() -> None:
    assert "codex" in HOST_INTEGRATIONS
    assert HOST_ENFORCEMENT["codex"] == "enforced" == CAPABILITIES["enforcement"]
    caps = SESSIONS["codex-app-server"]
    assert (caps.execution, caps.interactive, caps.prestart, caps.wake) == (
        "direct",
        True,
        True,
        "push",
    )
    assert (caps.dispatch_window, caps.user_direct_chat, caps.timer, caps.detach) == (
        False,
        True,
        False,
        False,
    )
    assert caps.oneshot and caps.read_only_enforced  # still the reviewer (CX004)


@pytest.mark.use_case("UC-CODEX-002")
def test_neutral_permissions_map_to_a_sandbox_and_an_approval_policy() -> None:
    sandbox = PERMISSION_NAMES["codex"]
    pairs = {mode: (sandbox[mode], CODEX_APPROVALS[mode]) for mode in sandbox}
    assert pairs == {
        "ask": ("read-only", "on-request"),
        "edits": ("workspace-write", "never"),
        "auto": ("danger-full-access", "never"),
        "full": ("danger-full-access", "never"),
    }
    assert config_args(model="m", effort="low", sandbox="danger-full-access", approval="never") == [
        "-c",
        'model="m"',
        "-c",
        'model_reasoning_effort="low"',
        "-c",
        'sandbox_mode="danger-full-access"',
        "-c",
        'approval_policy="never"',
    ]
    assert config_args(model=None, effort=None, sandbox="", approval="") == []


@pytest.mark.use_case("UC-CODEX-002")
def test_a_codex_data_directory_runs_orchestrator_and_worker_on_codex(home: Home) -> None:
    assert problems(home, CODEX) == []
    found = problems(
        home,
        {
            "plugins": {"host_integration": "codex"},
            "roles": {"worker": {"session": "codex-app-server"}},
        },
    )
    assert any(
        p.startswith("roles.orchestrator.session: plugins.host_integration 为 codex") for p in found
    )
    assert any(p.startswith("routine.enabled:") for p in found)
    mixed = problems(home, {"roles": {"worker": {"session": "codex-app-server"}}})
    assert any("为 claude-code 时 worker 不能用 codex-app-server" in p for p in mixed)


@pytest.mark.use_case("UC-CODEX-002")
def test_the_generated_plugin_uses_absolute_unquoted_paths(tmp_path: Path) -> None:
    python = tmp_path / "py" / "python.exe"
    checkout = tmp_path / "checkout"
    files = {
        k.as_posix(): json.loads(v)
        for k, v in plugin_files(python=python, checkout=checkout).items()
    }
    launcher = str(checkout / "plugin" / "bin" / "tsw_launch.py")
    mcp = files["codex/marketplace/plugins/task-steward/.mcp.json"]["mcpServers"]["tsw"]
    assert mcp["command"] == str(python)
    assert mcp["args"] == ["-X", "utf8", "-u", launcher, "mcp"]
    assert "--home" not in mcp["args"]
    assert mcp["env"] == {"TSW_HOST": "codex", "TSW_REPO": str(checkout)}
    hooks = files["codex/marketplace/plugins/task-steward/hooks/hooks.json"]["hooks"]
    assert sorted(hooks) == [
        "PostToolUse",
        "PreToolUse",
        "SessionStart",
        "Stop",
        "UserPromptSubmit",
    ]
    command = hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert command == f"{python} -X utf8 {launcher} guard PreToolUse --host codex"
    assert '"' not in command
    assert hooks["PreToolUse"][0]["matcher"] == "Bash|apply_patch"
    manifest = files["codex/marketplace/plugins/task-steward/.codex-plugin/plugin.json"]
    assert (manifest["mcpServers"], manifest["hooks"]) == ("./.mcp.json", "./hooks/hooks.json")
    market = files["codex/marketplace/.agents/plugins/marketplace.json"]
    assert market["name"] == "task-steward-local"
    assert market["plugins"][0]["name"] == "task-steward"


@pytest.mark.use_case("UC-CODEX-002")
def test_a_path_with_a_space_is_refused(tmp_path: Path) -> None:
    from tsw.errors import TswError  # noqa: PLC0415

    with pytest.raises(TswError) as raised:
        plugin_files(python=tmp_path / "Program Files" / "python.exe", checkout=tmp_path)
    assert raised.value.details["reason"] == "path_has_space"


@pytest.mark.use_case("UC-CODEX-003")
def test_apply_patch_headers_name_every_written_file() -> None:
    patch = (
        "*** Begin Patch\r\n"
        "*** Add File: notes/new.md\r\n+hello\r\n"
        "*** Update File: src/app.py\n*** Move to: src/main.py\n@@\n-a\n+b\n"
        "*** Delete File: ../../ledger/segment-1.jsonl  \n"
        "*** End Patch\n"
    )
    assert patch_paths(patch) == [
        "notes/new.md",
        "src/app.py",
        "src/main.py",
        "../../ledger/segment-1.jsonl",
    ]
    assert patch_paths("echo no patch") == []


@pytest.mark.use_case("UC-CODEX-003")
def test_apply_patch_into_the_dashboard_token_folder_is_a_secret() -> None:
    inside = "*** Begin Patch\n*** Add File: state/tsw-dashboard-secret/x\n+t\n*** End Patch\n"
    outside = "*** Begin Patch\n*** Add File: docs/tsw-dashboard-secret.md\n+t\n*** End Patch\n"
    assert touches_secret("apply_patch", {"command": inside})
    assert not touches_secret("apply_patch", {"command": outside})


@pytest.mark.use_case("UC-CODEX-003")
def test_a_codex_hook_takes_its_session_from_the_payload() -> None:
    env = {SESSION_ENV: "local_claude", "PATH": "x"}
    payload = {"session_id": "019a-thread", "cwd": "."}
    assert host_env(env, payload, None) == env  # Claude Code: unchanged
    codex = host_env(env, payload, "codex")
    assert (codex[SESSION_ENV], codex[HOST_ENV], codex["PATH"]) == ("019a-thread", "codex", "x")
    assert SESSION_ENV not in host_env(env, {"cwd": "."}, "codex")


@pytest.mark.use_case("UC-CODEX-004")
def test_a_batch_shim_is_started_without_cmd_so_line_breaks_arrive(tmp_path: Path) -> None:
    """``codex queue --message`` carries multi-line words; cmd.exe would cut them at the first
    line break, so a batch file that only forwards to one program is started directly."""
    from tsw.host.codex_threads import direct_program  # noqa: PLC0415

    forward = tmp_path / "fwd.cmd"
    forward.write_text('@"C:\\py\\python.exe" "C:\\t\\fake codex.py" %*\r\n', encoding="utf-8")
    assert direct_program(str(forward)) == ["C:\\py\\python.exe", "C:\\t\\fake codex.py"]
    npm = tmp_path / "codex.cmd"
    npm.write_text(
        "@ECHO off\r\nGOTO start\r\n:start\r\nSETLOCAL\r\n"
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
        '"%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n',
        encoding="utf-8",
    )
    (tmp_path / "node.exe").write_bytes(b"")
    program = direct_program(str(npm))
    assert program is not None and program[0] == str(tmp_path / "node.exe")
    assert Path(program[1]) == tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    other = tmp_path / "other.bat"
    other.write_text("@echo off\r\nset X=1\r\nfoo.exe %*\r\n", encoding="utf-8")
    assert direct_program(str(other)) is None
    assert direct_program("C:\\bin\\codex.exe") == ["C:\\bin\\codex.exe"]


def test_codex_processes_never_open_a_console_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A console program started from a process without a console opens a window of its own on
    Windows: every process the Codex host starts asks for none (CREATE_NO_WINDOW), and the turn
    runner gets a hidden console instead of none (T371)."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    from tsw.host import codex_install, codex_threads  # noqa: PLC0415
    from tsw.review.process import NO_WINDOW  # noqa: PLC0415

    if sys.platform != "win32":
        assert NO_WINDOW == 0
        return
    assert NO_WINDOW == 0x08000000
    assert codex_threads.DETACHED & NO_WINDOW
    assert not codex_threads.DETACHED & 0x00000008  # never DETACHED_PROCESS
    seen: list[int] = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""
        pid = 1

    def record(*_args: Any, **kwargs: Any) -> Done:
        seen.append(int(kwargs.get("creationflags", 0)))
        return Done()

    monkeypatch.setattr(subprocess, "Popen", record)
    monkeypatch.setattr(subprocess, "run", record)
    codex_threads._spawn(["codex"], env=None, cwd=tmp_path)  # pyright: ignore[reportPrivateUsage]
    codex_threads._end_tree(1)  # pyright: ignore[reportPrivateUsage]
    codex_threads.queue_turn("t1", "hi", cwd=tmp_path, executable=sys.executable)
    codex_install.run(sys.executable, {}, "--version")
    assert len(seen) == 4
    assert all(flags & NO_WINDOW for flags in seen), [hex(f) for f in seen]
