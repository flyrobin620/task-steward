"""``tsw setup``'s host question with the Copilot plugin registered (T406, M-T406-3): one host per
data directory, offered by what this machine has. One host found: chosen and shown, not asked;
both found: asked, Claude Code first; none: the default host, shown.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tsw.setup import questions as q

pytestmark = pytest.mark.use_case("UC-SETUP-001")
CHECKOUT = Path(__file__).resolve().parents[4]


def machine(tmp_path: Path, *, claude: bool, copilot: bool) -> dict[str, str]:
    """An environment whose PATH and LOCALAPPDATA hold the apps asked for, and nothing else."""
    bin_dir, local = tmp_path / "bin", tmp_path / "local"
    bin_dir.mkdir(exist_ok=True)
    if claude:
        (bin_dir / "claude.exe").write_bytes(b"")
    if copilot:
        app = local / "Programs" / "GitHub Copilot" / "github.exe"
        app.parent.mkdir(parents=True, exist_ok=True)
        app.write_bytes(b"")
    return {"PATH": str(bin_dir), "LOCALAPPDATA": str(local), "PATHEXT": ".EXE"}


def host(env: dict[str, str]) -> q.Question:
    return next(x for x in q.questions(env, CHECKOUT) if x.id == "host")


@pytest.mark.parametrize(
    ("claude", "copilot", "offered"),
    [
        (True, False, ("claude-code",)),
        (False, True, ("copilot",)),
        (True, True, ("claude-code", "copilot")),
        (False, False, ("claude-code",)),
    ],
)
def test_the_hosts_offered_are_the_ones_this_machine_has(
    tmp_path: Path, claude: bool, copilot: bool, offered: tuple[str, ...]
) -> None:
    question = host(machine(tmp_path, claude=claude, copilot=copilot))
    assert question.choices == offered and question.default == offered[0]
    # A single host is chosen without asking; with both the user picks.
    assert (q.preset(question) is None) == (len(offered) > 1)


def test_a_single_host_is_shown_not_asked(tmp_path: Path) -> None:
    question = host(machine(tmp_path, claude=False, copilot=True))
    said: list[str] = []

    def read(prompt: str) -> str:
        raise AssertionError(f"asked: {prompt}")

    answers = q.ask([question], {}, read, said.append)
    assert answers == {"host": "copilot"}
    assert any(line.startswith("宿主：copilot") for line in said)


def test_both_hosts_are_asked_with_claude_code_first(tmp_path: Path) -> None:
    question = host(machine(tmp_path, claude=True, copilot=True))
    prompts: list[str] = []

    def read(prompt: str) -> str:
        prompts.append(prompt)
        return ""

    assert q.ask([question], {}, read, lambda _text: None) == {"host": "claude-code"}
    assert "[claude-code / copilot]" in prompts[0] and "默认 claude-code" in prompts[0]


def test_no_host_found_stops_the_install_and_says_where_tsw_looked(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=False, copilot=False)
    problem = q.no_host_problem(env)
    assert problem is not None and problem.startswith("host：")
    assert "claude" in problem and "github.exe" in problem
    assert q.no_host_problem(machine(tmp_path, claude=True, copilot=False)) is None


def test_reviewers_without_a_command_line_are_not_offered(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=True, copilot=False)
    reviewer = next(x for x in q.questions(env, CHECKOUT) if x.id == "reviewer")
    assert reviewer.choices == ("claude-headless", "none")
    assert reviewer.default == "claude-headless"


def test_a_single_reviewer_of_the_hosts_own_vendor_is_a_warning(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=True, copilot=False)
    warning = q.same_host_reviewer_warning(env, "claude-code")
    assert warning is not None and "claude-headless" in warning
    assert q.same_host_reviewer_warning(env, "copilot") is None
    # Another reviewer besides it: no warning.
    (tmp_path / "bin" / "codex.exe").write_bytes(b"")
    assert q.same_host_reviewer_warning(env, "claude-code") is None


def test_a_machine_with_only_the_copilot_app_installs_for_copilot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.setup import steps  # noqa: PLC0415

    env = {**machine(tmp_path, claude=False, copilot=True), "TSW_STATE_DIR": str(tmp_path / "s")}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ctx = steps.context(env, answers={}, require_answers=False)
    assert ctx.host.name == "copilot" and ctx.claude
    checked = steps.check(ctx)
    assert not any(p.startswith("claude：") or p.startswith("host：") for p in checked["problems"])
    # The chosen host's own app missing names it, not Claude Code.
    (tmp_path / "bare").mkdir()
    none = machine(tmp_path / "bare", claude=False, copilot=False)
    bare = steps.check(steps.context(none, answers={"host": "copilot"}, require_answers=False))
    assert any(p.startswith("host：") for p in bare["problems"])


def test_an_answers_file_may_name_a_reviewer_the_machine_lacks(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=True, copilot=False)
    qs = q.questions(env, CHECKOUT)
    answers, problems = q.normalize({"home": str(tmp_path / "data"), "reviewer": "copilot-cli"}, qs)
    assert problems == [] and answers["reviewer"] == "copilot-cli"
    assert "copilot" in str(q.reviewer_warning(env, "copilot-cli"))
    _, refused = q.normalize({"home": str(tmp_path / "data"), "reviewer": "gpt"}, qs)
    assert any(p.startswith("reviewer：") for p in refused)


def test_a_reviewer_typed_must_be_one_offered(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=True, copilot=False)
    reviewer = next(x for x in q.questions(env, CHECKOUT) if x.id == "reviewer")
    assert "copilot-cli" not in reviewer.choices
    assert q.typed(reviewer, "copilot-cli")[1]  # typed or offered as a default: refused
    assert q.starting_default(reviewer, {"reviewer": "copilot-cli"}) == reviewer.default
    assert q.typed(reviewer, "claude-headless") == ({"reviewer": "claude-headless"}, [])


def test_the_copilot_app_is_not_listed_as_claude_code(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=False, copilot=True)
    app = str(tmp_path / "local" / "Programs" / "GitHub Copilot" / "github.exe")
    assert q.reviewer_executable(env, "claude-headless", app) is None
    claude = tmp_path / "bin" / "claude.exe"
    claude.write_bytes(b"")
    assert q.reviewer_executable(env, "claude-headless", str(claude)) == str(claude)


def _copilot_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **answers: object) -> object:
    from tsw.setup import steps  # noqa: PLC0415

    env = {**machine(tmp_path, claude=False, copilot=True), "TSW_STATE_DIR": str(tmp_path / "s")}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return steps.context(env, answers={"home": str(tmp_path / "data"), **answers})


def test_a_new_copilot_data_directory_gets_the_hosts_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.config import load_config  # noqa: PLC0415
    from tsw.home import open_home  # noqa: PLC0415
    from tsw.setup import steps  # noqa: PLC0415

    ctx: steps.Context = _copilot_ctx(tmp_path, monkeypatch)  # type: ignore[assignment]
    layer = steps._new_config(ctx)  # pyright: ignore[reportPrivateUsage]
    assert layer["roles"]["worker"]["session"] == "copilot-app"
    assert layer["update"]["auto_on_app_close"] is False
    assert layer["plugins"]["host_integration"] == "copilot"
    report = steps._home(ctx, apply=True)  # pyright: ignore[reportPrivateUsage]
    assert report["config_valid"] is True, report.get("config_problems")
    config = load_config(open_home(tmp_path / "data"))
    assert config.get("roles.orchestrator.session") == "copilot-app"
    # The worker instructions are written in the app's words.
    assert "send_session_message" in (tmp_path / "data" / "roles" / "worker.md").read_text("utf-8")


def test_an_existing_data_directory_keeps_its_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.setup import steps  # noqa: PLC0415

    ctx: steps.Context = _copilot_ctx(tmp_path, monkeypatch)  # type: ignore[assignment]
    steps._home(ctx, apply=True)  # pyright: ignore[reportPrivateUsage]
    (tmp_path / "bin" / "claude.exe").write_bytes(b"")
    other = steps.context(
        dict(ctx.env), answers={"home": str(tmp_path / "data"), "host": "claude-code"}
    )
    problems = steps.check(other)["problems"]
    assert any(p.startswith("host：") and "copilot" in p for p in problems)
    assert not any(p.startswith("host：") for p in steps.check(ctx)["problems"])


def test_the_uninstall_takes_the_wiring_back_after_the_app_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.hosts.copilot import install  # noqa: PLC0415
    from tsw.setup import steps  # noqa: PLC0415

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    ctx: steps.Context = _copilot_ctx(tmp_path, monkeypatch)  # type: ignore[assignment]
    steps._home(ctx, apply=True)  # pyright: ignore[reportPrivateUsage]
    values = ctx.desired_env()
    ctx.record.begin("plugin", {})
    ctx.record.finish("plugin", after={})
    ctx.record.begin("user_settings", install.settings_ownership(ctx.env))
    ctx.record.step("user_settings")["written_env"] = values
    ctx.record.save()
    install.apply_user_settings(ctx.env, values, (), tmp_path / "backups")
    # The app is uninstalled first: the plugin step needs none on this host.
    (tmp_path / "local" / "Programs" / "GitHub Copilot" / "github.exe").unlink()
    # The saved answers name the host whose app is gone: still the install's host.
    gone = steps.context(dict(ctx.env), answers={"home": str(tmp_path / "data"), "host": "copilot"})
    assert gone.claude is None and gone.host.name == "copilot"
    report = steps.uninstall(gone)
    assert report["removed"]["plugin"]["ok"] is True
    assert len(report["removed"]["user_settings"]["changed"]) == 2
    assert not install.hooks_path(ctx.env).exists()


def test_a_claude_given_to_the_install_offers_its_reviewer(tmp_path: Path) -> None:
    env = machine(tmp_path, claude=False, copilot=True)
    claude = tmp_path / "elsewhere" / "claude.exe"
    claude.parent.mkdir()
    claude.write_bytes(b"")
    assert "claude-headless" not in q.found_reviewers(env)
    # ``--claude`` names it: claude-headless is offered (and kept as an earlier answer).
    reviewer = next(x for x in q.questions(env, CHECKOUT, str(claude)) if x.id == "reviewer")
    assert "claude-headless" in reviewer.choices
    assert q.starting_default(reviewer, {"reviewer": "claude-headless"}) == "claude-headless"
    # The same-vendor warning counts it the same way.
    assert q.same_host_reviewer_warning(env, "claude-code") is None
    warning = q.same_host_reviewer_warning(env, "claude-code", str(claude))
    assert warning is not None and "claude-headless" in warning
