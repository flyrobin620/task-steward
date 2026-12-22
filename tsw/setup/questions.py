"""The one question list of ``tsw setup`` (DN009 §6).

The terminal entry asks these one by one (``install --interactive``); the session entry reads
them from ``tsw setup check --questions`` and asks the same ones in the conversation. Which
questions there are, which are required, their defaults and where each answer goes are defined
here only. The data directory has no default (the user's decision of 2026-11-19): an empty answer
is asked again, an answers file without it is refused. Repositories and accounts are never asked:
the user adds them in the main session after the install (DN009 §6.1).
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from tsw.config import DEFAULTS, EFFORTS, MODEL_ID, VERSION
from tsw.plugins.catalog import CHANNELS, HOST_INTEGRATIONS
from tsw.plugins.words import w
from tsw.review import models as reviewer_models
from tsw.review.models import ModelList

# Reviewers without a fallback (DN006 §6.2, §6.3): ``claude -p`` and Copilot CLI started by
# tsw. Codex keeps the configuration's default fallback.
NO_FALLBACK = frozenset({"claude-headless", "copilot-cli"})
# The model questions depend on the reviewer answer: their choices are the chosen reviewer's
# models on this machine (DN041).
MODEL_QUESTIONS = ("reviewer_model", "reviewer_effort")
# Lists a reviewer's models; the terminal entries pass one, the answers-file paths do not list.
Lister = Callable[[str], ModelList]
# No self-review at all (DN004 §9): review.self_review is off.
NO_REVIEW = "none"
REVIEWERS = ("codex-app-server", "claude-headless", "copilot-cli", NO_REVIEW)
# The command line each reviewer that tsw starts needs.
COMMANDS = {"codex-app-server": "codex", "claude-headless": "claude", "copilot-cli": "copilot"}
# What each choice means, shown next to its value (DN048 §3); a choice without one shows its
# value only.
CHOICE_LABELS: dict[str, str] = {
    "codex-app-server": "Codex",
    "claude-headless": "Claude（tsw 启动的 claude -p）",
    "copilot-cli": "GitHub Copilot CLI",
    "none": "不做自评审",
    "in-session": "只在会话中",
    "teams-chat": "另加 Teams 自聊",
    "claude-code": "Claude Code",
}


def short_names() -> dict[str, str]:
    return {
        "home": "数据目录",
        "checkout": "产品检出",
        "language": "交流语言",
        "reviewer": "评审器",
        "reviewer_model": "评审模型",
        "reviewer_effort": "推理强度",
        "human_channels": "怎样找到你",
        "host": "宿主",
        "dashboard": "Dashboard 常驻服务",
        "dashboard_port": "Dashboard 端口",
        "workdeck": "接入 workdeck",
        "user_settings": f"维护 {w('settings_label')}",
    }


@dataclass(frozen=True)
class Question:
    id: str
    prompt: str
    kind: str  # path | text | choice | bool | int
    writes: str
    default: Any = None
    required: bool = False
    choices: tuple[str, ...] = ()
    note: str = ""
    asked_by: str = "setup"  # setup | entry (asked before tsw setup runs)
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def short(self) -> str:
        """The question's name on the line it collapses to once answered (DN048 §3)."""
        return short_names().get(self.id, self.id)

    @property
    def labels(self) -> dict[str, str]:
        """What each choice means (DN048 §3); choices without one are left out."""
        own: dict[str, str] = self.extra.get("labels") or {}
        return {
            c: own.get(c) or CHOICE_LABELS[c]
            for c in self.choices
            if c in own or c in CHOICE_LABELS
        }

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "prompt": self.prompt,
            "kind": self.kind,
            "required": self.required,
            "default": self.default,
            "writes": self.writes,
            "asked_by": self.asked_by,
        }
        if self.choices:
            out["choices"] = list(self.choices)
            if self.labels:
                out["labels"] = self.labels
        if self.note:
            out["note"] = self.note
        if self.extra.get("depends_on"):
            out["depends_on"] = self.extra["depends_on"]
        return out


def implemented_reviewers() -> tuple[str, ...]:
    """The reviewers ``review_run`` implements in this version, and ``none``: only these are
    offered (the user's decision of 2026-11-20, T308; T325 added the Claude and Copilot ones)."""
    from tsw.review.run import implemented  # noqa: PLC0415  (command line only)

    found = implemented()
    return tuple(name for name in REVIEWERS if name in found or name == NO_REVIEW)


def found_reviewers(env: Mapping[str, str], claude: str | None = None) -> tuple[str, ...]:
    """The implemented reviewers whose command line this machine has, and ``none``: only these
    are offered (T406, M-T406-5). ``claude`` is a Claude Code command line given to the install
    (``--claude``): it counts for ``claude-headless`` like one on ``PATH``."""
    return tuple(
        name
        for name in implemented_reviewers()
        if name == NO_REVIEW or reviewer_executable(env, name, claude)
    )


def detected_reviewer(env: Mapping[str, str], claude: str | None = None) -> str:
    """The first reviewer this machine has (Codex first); ``none`` when it has none."""
    return found_reviewers(env, claude)[0]


def same_host_reviewer_warning(
    env: Mapping[str, str], host: str | None, claude: str | None = None
) -> str | None:
    """When the only reviewer this machine has belongs to the chosen host, the work and its
    review come from the same vendor's models (T406, M-T406-5); found as the reviewer question
    finds them (``claude``: the install's ``--claude``)."""
    from tsw.plugins import registry  # noqa: PLC0415

    found = [name for name in found_reviewers(env, claude) if name != NO_REVIEW]
    if len(found) != 1 or not host:
        return None
    adapter = registry.adapter(found[0])
    if adapter is None or adapter.capabilities().host != host:
        return None
    return (
        f"reviewer：本机只找到评审器 {found[0]}，它与宿主 {host} 是同一家的模型；自评审由同一类"
        "模型做，独立性较弱。可以另装 codex 或其他评审器的命令行后重新运行安装"
    )


def reviewer_executable(
    env: Mapping[str, str], reviewer: str, claude: str | None = None
) -> str | None:
    """The command line a reviewer is listed with during the install: the ``claude`` the
    install found, else the reviewer's command on ``PATH``."""
    # ``claude`` is the chosen host's application: Claude Code's command line only when the host
    # is Claude Code (with Copilot chosen it is the Copilot app, T406).
    if reviewer == "claude-headless" and claude and Path(claude).stem.lower() == "claude":
        return claude
    command = reviewer_models.COMMANDS.get(reviewer)
    return shutil.which(command, path=env.get("PATH")) if command else None


def lister(
    env: Mapping[str, str],
    claude: str | None = None,
    before: Callable[[str], None] | None = None,
) -> Lister:
    """A lister for the terminal entries: each reviewer is listed once per run; ``before`` is
    told which reviewer is about to be listed (it takes a few seconds)."""
    cache: dict[str, ModelList] = {}

    def find(reviewer: str) -> ModelList:
        if reviewer not in cache:
            if before is not None:
                before(reviewer)
            executable = reviewer_executable(env, reviewer, claude)
            cache[reviewer] = reviewer_models.list_models(reviewer, executable)
        return cache[reviewer]

    return find


def model_label(model: reviewer_models.Model) -> str:
    """A model's line in a choice: its name, and the full ID an alias stands for."""
    name = model.name if model.name and model.name != model.id else ""
    also = "、".join(model.also)
    if name and also:
        return f"{name}（{also}）"
    return name or also


def bind(q: Question, answers: Mapping[str, Any], find: Lister | None) -> Question | None:
    """The question as it is asked now (DN041): the model questions become a choice among
    the chosen reviewer's models (or the efforts the chosen model supports), or a typed answer
    when the list cannot be had; None when they are not asked (no reviewer, or no lister)."""
    if q.id not in MODEL_QUESTIONS:
        return q
    reviewer = answers.get("reviewer")
    if find is None or reviewer not in reviewer_models.BUILTIN:
        return None
    found = find(str(reviewer))
    if q.id == "reviewer_model":
        default = reviewer_models.preselect_model(found, None)
        if found.available:
            labels = {m.id: model_label(m) for m in found.models}
            return replace(
                q,
                kind="choice",
                choices=tuple(m.id for m in found.models),
                default=default,
                extra={**q.extra, "labels": {k: v for k, v in labels.items() if v}},
            )
        return replace(
            q,
            kind="text",
            default=default,
            note=f"取不到 {reviewer} 的模型列表（{found.error}）：输入模型 ID；"
            "它未经核实，第一轮评审时核实，不可用即失败",
        )
    model = answers.get("reviewer_model")
    efforts = reviewer_models.efforts_for(found, model)
    default = reviewer_models.preselect_effort(found, model, None)
    if efforts:
        return replace(q, kind="choice", choices=efforts, default=default)
    return replace(q, kind="text", default=default, note="取不到这个模型支持的推理强度：输入一个")


def reviewer_warning(env: Mapping[str, str], reviewer: str | None = None) -> str | None:
    """Why tasks could not finish their self-review on this machine with the chosen reviewer,
    or None."""
    name = reviewer or detected_reviewer(env)
    command = COMMANDS.get(name)
    if command is None or shutil.which(command, path=env.get("PATH")):
        return None
    if command == "copilot":
        return (
            "copilot：找不到 GitHub Copilot CLI。选择的评审器 copilot-cli 需要已登录的 copilot "
            "命令行（例如 npm install -g @github/copilot，再 copilot login），否则任务完成不了"
            "自评审。安装可以照常完成，之后装好即可；也可以改选 claude-headless"
        )
    if command == "claude":
        return (
            "claude：找不到 Claude Code 命令行。选择的评审器 claude-headless 由 tsw 启动 "
            "claude -p，需要 PATH 中有已登录的 claude 命令行（在终端运行一次 claude 登录），"
            "否则任务完成不了自评审。安装可以照常完成，之后装好即可"
        )
    return (
        "codex：找不到 Codex 命令行。选择的评审器 codex-app-server 需要已登录的 codex 命令行"
        "（例如 npm install -g @openai/codex，再 codex login），否则任务完成不了自评审。"
        "安装可以照常完成，之后装好 Codex 即可；也可以改选 claude-headless 或 copilot-cli"
    )


def workdeck_found(env: Mapping[str, str]) -> bool:
    """Whether this machine has the workdeck command line (DN009 §5 step 7, T309)."""
    return shutil.which("workdeck", path=env.get("PATH")) is not None


def questions(env: Mapping[str, str], checkout: Path, claude: str | None = None) -> list[Question]:
    windows = sys.platform == "win32"
    return [
        Question(
            "home",
            "数据目录位置（账本、任务书与报告都放在这里；给出新目录，或已有的数据目录以复用）",
            "path",
            f"tsw init --home、{w('settings_label')}的 env.TSW_HOME",
            required=True,
            note="必填，没有默认值；不要放在产品检出或其他 git 仓库中",
        ),
        Question(
            "checkout",
            "产品检出位置（已有检出时复用）",
            "path",
            "install.json、数据目录的 product_repo",
            default=str(checkout),
            asked_by="entry",
            note="由入口在运行 tsw setup 之前决定：终端入口"
            "为 setup.ps1 所在的检出，会话入口由取检出"
            "脚本克隆到固定位置；tsw setup 使用运行它的检出",
        ),
        Question(
            "language",
            "与你交流使用的语言（BCP 47 标签）",
            "text",
            "control.language",
            default=str(DEFAULTS["control"]["language"]),
        ),
        Question(
            "reviewer",
            "worker 自评审使用的评审器",
            "choice",
            "roles.reviewer",
            default=detected_reviewer(env, claude),
            choices=found_reviewers(env, claude),
            note="codex-app-server：Codex（需要已登录的 codex 命令行）；"
            "claude-headless：tsw 启动的只读 claude -p（需要已登录的 claude 命令行）；"
            "copilot-cli：GitHub Copilot CLI（需要已登录的 copilot 命令行）；"
            "none：不做自评审（review.self_review 为 off，DN004 §9）",
        ),
        Question(
            "reviewer_model",
            "评审模型（所选评审器在本机实际可用的模型）",
            "model",
            "roles.reviewer.model",
            note="选了评审器（不是 none）时问；列表用 tsw setup models --reviewer <评审器> "
            "--json 取得（DN041）；没有回答时用代码默认值",
            extra={"depends_on": "reviewer"},
        ),
        Question(
            "reviewer_effort",
            "评审的推理强度（所选模型支持的）",
            "effort",
            "roles.reviewer.effort",
            note="选了评审器（不是 none）时问；从 tsw setup models 给出的该模型的 efforts 中选",
            extra={"depends_on": "reviewer_model"},
        ),
        Question(
            "human_channels",
            "需要你决定的事怎样找到你：只在会话中，或另加 Teams 自聊",
            "choice",
            "plugins.human_channels（input.channels 随之推导）",
            default="in-session",
            choices=("in-session", "teams-chat"),
            note="teams-chat 表示会话中之外另加 Teams 自聊（需要 WorkIQ）",
        ),
        host_question(env),
        Question(
            "dashboard",
            "是否把 Dashboard 装成登录时启动的常驻服务",
            "bool",
            "tsw dashboard install",
            default=windows,
            note="" if windows else "本操作系统还不支持常驻服务",
        ),
        Question(
            "dashboard_port",
            "Dashboard 常驻服务的端口",
            "int",
            "dashboard.port",
            default=int(DEFAULTS["dashboard"]["port"]),
        ),
        Question(
            "workdeck",
            "是否把 Dashboard 接入本机的 workdeck 门户（workdeck plugin add）",
            "bool",
            "workdeck plugin add、install.json",
            default=workdeck_found(env),
            note="接入后门户为 TaskSteward 的会话显示任务标签，Dashboard 中的会话链接在门户中打开；"
            "workdeck 中已有 id 为 tsw 的插件时替换它（workdeck 先备份配置）"
            if workdeck_found(env)
            else "找不到 workdeck 命令，不接入",
        ),
        Question(
            "user_settings",
            f"是否允许安装脚本维护 {w('settings_label')}（先备份，"
            "只改 env.TSW_HOME、env.TSW_PYTHON 与"
            "tsw 的 auto 模式规则）",
            "bool",
            "install.json",
            default=True,
            note="不允许时安装结束会输出要你手工合并的文本",
        ),
    ]


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("y", "yes", "true", "1", "是", "好"):
            return True
        if lowered in ("n", "no", "false", "0", "否", "不"):
            return False
    return None


def normalize(answers: Mapping[str, Any], qs: list[Question]) -> tuple[dict[str, Any], list[str]]:
    """Answers with defaults filled in, and the problems (missing required, bad values)."""
    known = {q.id: q for q in qs}
    problems = [f"未知的答案：{key}" for key in answers if key not in known]
    out: dict[str, Any] = {}
    for q in qs:
        value = answers.get(q.id)
        if value is None or (isinstance(value, str) and not value.strip()):
            if q.required:
                problems.append(f"{q.id}：必填（{q.prompt}）")
                continue
            value = q.default
        if q.id in MODEL_QUESTIONS and value is None:
            continue  # not answered: the reviewer's default model and effort (DN041)
        if q.id == "reviewer_model" and not MODEL_ID.match(str(value).strip()):
            problems.append(f"{q.id}：模型 ID 格式不正确（{value}）")
            continue
        if q.id == "reviewer_effort" and str(value).strip() not in EFFORTS:
            # Whatever the question was bound to: the configuration accepts only these
            # (review T330 PR #80), so the install does not stop after changing the machine.
            problems.append(f"{q.id}：须为 {' / '.join(EFFORTS)} 之一（{value}）")
            continue
        if q.kind == "path":
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                problems.append(f"{q.id}：须为绝对路径（{value}）")
                continue
            out[q.id] = str(path)
        elif q.kind == "bool":
            parsed = _bool(value)
            if parsed is None:
                problems.append(f"{q.id}：须为是或否（{value}）")
                continue
            out[q.id] = parsed
        elif q.kind == "int":
            try:
                number = int(value)
            except (TypeError, ValueError):
                problems.append(f"{q.id}：须为整数（{value}）")
                continue
            if not 1 <= number <= 65535:
                problems.append(f"{q.id}：端口须在 1–65535 之间（{value}）")
                continue
            out[q.id] = number
        elif q.kind == "choice":
            text = str(value).strip()
            # An answers file may name a reviewer this machine lacks the command line of, or a
            # host whose app is gone (an uninstall after the app's): offered only when found,
            # but accepted, and ``check`` says what is missing (DN009 §6, T406). Typed answers
            # are held to the choices (:func:`typed`).
            if q.id == "reviewer":
                allowed: tuple[str, ...] = implemented_reviewers()
            elif q.id == "host":
                from tsw.plugins import registry  # noqa: PLC0415

                allowed = tuple(registry.host_integrations())
            else:
                allowed = q.choices
            if text not in allowed:
                problems.append(f"{q.id}：须为 {' / '.join(q.choices)} 之一（{value}）")
                continue
            out[q.id] = text
        else:
            out[q.id] = str(value).strip()
    return out, problems


def config_layer(answers: Mapping[str, Any]) -> dict[str, Any]:
    """The initial configuration of a new data directory (DN009 §5 step 3): language, reviewer,
    human channels, host and the Dashboard port; never repositories or accounts (DN009 §6.1)."""
    channels = ["in-session"]
    if answers.get("human_channels") == "teams-chat":
        channels.append("teams-chat")
    channels = [c for c in channels if c in CHANNELS]
    from tsw.guidance import default_gpt_preset  # noqa: PLC0415

    layer: dict[str, Any] = {
        "version": VERSION,
        "control": {"language": answers["language"]},
        "plugins": {
            "host_integration": answers["host"],
            "human_channels": channels,
        },
        "dashboard": {"port": answers["dashboard_port"]},
        "model_guidance": default_gpt_preset(),
    }
    reviewer = answers.get("reviewer")
    if reviewer in reviewer_models.BUILTIN:
        model, effort = reviewer_models.BUILTIN[str(reviewer)]
        chosen: dict[str, Any] = {"session": reviewer}
        if reviewer in NO_FALLBACK:
            chosen["fallback_session"] = None
        chosen["model"] = answers.get("reviewer_model") or model
        chosen["effort"] = answers.get("reviewer_effort") or effort
        layer["roles"] = {"reviewer": chosen}
    elif reviewer == NO_REVIEW:
        layer["review"] = {"self_review": "off"}
    return layer


def config_differences(values: Mapping[str, Any], answers: Mapping[str, Any]) -> list[str]:
    """How an existing data directory's effective configuration differs from the answers; the
    install never changes it (DN009 §5 step 3), it only reports."""
    from tsw.config import get  # noqa: PLC0415

    wanted = config_layer(answers)
    found: list[str] = []
    for dotted in (
        "control.language",
        "plugins.host_integration",
        "plugins.human_channels",
        "dashboard.port",
    ):
        mine, theirs = get(wanted, dotted), get(dict(values), dotted)
        if mine != theirs:
            found.append(f"{dotted}：配置为 {theirs!r}，答案为 {mine!r}")
    reviewer = get(dict(values), "roles.reviewer.session")
    off = get(dict(values), "review.self_review") == "off"
    if answers.get("reviewer") == NO_REVIEW:
        if not off:
            found.append("review.self_review：配置为开启，答案为 none（不做自评审）")
    elif off:
        found.append(f"review.self_review：配置为 off，答案为 {answers.get('reviewer')!r}")
    elif reviewer != answers.get("reviewer"):
        found.append(
            f"roles.reviewer.session：配置为 {reviewer!r}，答案为 {answers.get('reviewer')!r}"
        )
    else:
        for key in ("model", "effort"):
            mine = answers.get(f"reviewer_{key}")
            theirs = get(dict(values), f"roles.reviewer.{key}")
            if mine and mine != theirs:
                found.append(f"roles.reviewer.{key}：配置为 {theirs!r}，答案为 {mine!r}")
    return found


def found_hosts(env: Mapping[str, str]) -> tuple[str, ...]:
    """The hosts whose application this machine has (each host plugin looks for its own,
    ``setup_steps().find_claude``), in the registry's order (the default host first)."""
    from tsw.plugins import registry  # noqa: PLC0415

    found: list[str] = []
    for name in HOST_INTEGRATIONS:
        try:
            located = registry.host(name).setup_steps().find_claude(env)
        except Exception:  # a host that cannot tell is not offered
            located = None
        if located:
            found.append(name)
    return tuple(found)


def host_question(env: Mapping[str, str]) -> Question:
    """Which host the data directory is for: one per data directory (DN049 §3.7). Offered are
    the hosts whose application this machine has; with one (or none) it is chosen and shown,
    not asked, so the user sees which was found; with several the user picks, the default host
    first (T406, M-T406-3)."""
    default = HOST_INTEGRATIONS[0]
    found = found_hosts(env)
    if len(found) > 1:
        note = f"本机找到 {'、'.join(found)}，选一个（默认 {found[0]}）"
        choices = found
    elif found:
        note = f"本机只找到 {found[0]} 的 app；要用其他宿主时先安装它的 app 再运行安装"
        choices = found
    else:
        note = "本机找不到任何宿主的 app：安装不能继续（见 check 的 problems）"
        choices = (default,)
    return Question(
        "host",
        "宿主",
        "choice",
        "plugins.host_integration、plugins.sessions",
        default=choices[0],
        choices=choices,
        note=note,
    )


def no_host_problem(env: Mapping[str, str]) -> str | None:
    """The install cannot go on when this machine has no host's application (T406, M-T406-5):
    how tsw looks for each, so the user can install one or fix ``PATH`` first."""
    if found_hosts(env):
        return None
    from tsw.plugins import registry  # noqa: PLC0415

    searches = [
        str(getattr(registry.host(name).setup_steps(), "APP_SEARCH", name))
        for name in HOST_INTEGRATIONS
    ]
    return (
        "host：本机找不到任何宿主的 app，安装不能继续。tsw 这样找："
        + "；".join(searches)
        + "。装好其中一个（或把它加进 PATH）后重新运行安装"
    )


def preset(q: Question) -> tuple[Any] | None:
    """The answer of a question that is not asked on this machine, in a 1-tuple: a single host
    is chosen without asking, and without a workdeck command there is nothing to ask (T309)."""
    if q.id == "host" and len(q.choices) == 1:
        return (q.choices[0],)
    if q.id == "workdeck" and q.default is False:
        return (False,)
    return None


def typed(q: Question, value: Any) -> tuple[dict[str, Any], list[str]]:
    """An answer typed in a terminal entry, or offered as its default: as :func:`normalize`, and
    a choice must be one the question lists now (an answers file may still name a reviewer this
    machine lacks, T406)."""
    checked, problems = normalize({q.id: value}, [q])
    if not problems and q.kind == "choice" and q.choices and checked[q.id] not in q.choices:
        problems = [f"{q.id}：须为 {' / '.join(q.choices)} 之一（{value}）"]
    return checked, problems


def starting_default(q: Question, previous: Mapping[str, Any]) -> Any:
    """The answer offered first: an earlier answer this version still accepts, else the
    question's default."""
    default = previous.get(q.id, q.default)
    if default not in (None, "") and typed(q, default)[1]:
        return q.default  # an earlier answer this version (or this machine) no longer offers
    return default


def ask(
    qs: list[Question],
    previous: Mapping[str, Any],
    read: Callable[[str], str],
    say: Callable[[str], None],
    find: Lister | None = None,
) -> dict[str, Any]:
    """Ask in the terminal; an earlier answer is offered as the default. The entry's own
    questions (``asked_by: entry``) are shown, not asked; the model questions are asked with
    the chosen reviewer's list from ``find`` (DN041)."""
    answers: dict[str, Any] = {}
    for unbound in qs:
        q = bind(unbound, answers, find)
        if q is None:
            continue
        if q.asked_by != "setup":
            say(f"{q.prompt}：{q.default}（{q.note}）")
            continue
        fixed = preset(q)
        if fixed is not None:
            answers[q.id] = fixed[0]
            if q.id == "host":  # shown, so a host the machine did not find is noticed
                say(f"{q.prompt}：{fixed[0]}（{q.note}）")
            continue
        default = starting_default(q, previous)
        while True:
            hint = ""
            if q.choices:
                hint = f" [{' / '.join(q.choices)}]"
            elif q.kind == "bool":
                hint = " [是 / 否]"
            shown = default
            if isinstance(default, bool):
                shown = "是" if default else "否"
            suffix = f"（默认 {shown}）" if default not in (None, "") else ""
            if q.note:
                say(f"  {q.note}")
            for choice, label in q.labels.items() if q.id in MODEL_QUESTIONS else ():
                say(f"    {choice}：{label}")
            reply = read(f"{q.prompt}{hint}{suffix}：").strip()
            value: Any = reply or default
            if value in (None, ""):
                say("  这一项必须由你给出。")
                continue
            checked, problems = typed(q, value)
            if problems:
                say("  " + "；".join(problems))
                continue
            answers[q.id] = checked[q.id]
            break
    return answers
