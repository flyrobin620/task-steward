"""The ``copilot`` host integration's generated files (CP006 §2, CP012 §1).

``tsw host render`` for a data directory whose ``plugins.host_integration`` is ``copilot``
writes, from the same sources as Claude Code's (DN049 §3.5), each rendered with the Copilot
slot texts (:mod:`tsw.hosts.copilot.slots`):

- ``AGENTS.md``: the main session's instructions (Claude Code's ``CLAUDE.md``);
- ``.github/skills/<name>/SKILL.md``: the main session's skills (``tsw-orchestrate``,
  ``handle-input``, ``task-intake``, ``gh-account``, ``tsw-update``, ``tsw-demo``, the channel
  skills); the app reads ``.github/skills/`` (T403 H1);
- ``roles/worker.md``: the worker instructions every worker's prompt starts with;
- ``copilot/plugin/hooks.json`` and ``mcp.json``: the reference copy of tsw's wiring in the app
  (:mod:`tsw.hosts.copilot.install`).

A few sentences of the shared skills that are outside any slot name Claude Code's tools or
wrappers; :data:`REWRITES` replaces them for this host, each exactly once, and the render refuses
when one is no longer found (a source changed under it), so no Claude Code word is left behind
unnoticed. No ``.claude/settings*.json`` and no permission rules: the app has none (CP008 §4).
"""

from __future__ import annotations

import json
from pathlib import Path

from tsw.config import DEFAULTS, language_shown, load_config
from tsw.errors import rejected
from tsw.home import Home
from tsw.host.render import remove_obsolete_skill, slotted
from tsw.hosts.copilot import install
from tsw.hosts.copilot.slots import texts
from tsw.roles import render_roles
from tsw.storage.fs import atomic_write

SOURCES = Path(__file__).resolve().parents[2] / "host"
SKILLS_DIR = Path(".github") / "skills"
SKILLS = {
    "tsw-orchestrate": "orchestrate_skill.md",
    "handle-input": "handle_input_skill.md",
    "task-intake": "task_intake_skill.md",
    "gh-account": "gh_account_skill.md",
    "tsw-update": "update_skill.md",
    "tsw-demo": "demo_skill.md",
    "teams-chat": "teams_chat_skill.md",
}
# Legacy skill names replaced by a newer name (T434): removed on render so they stop shadowing
# built-in host skills (Copilot app reads both .github/skills and .claude/skills, CP006 §2).
OBSOLETE_SKILLS = ("orchestrate",)
CLAUDE_SKILLS_DIR = Path(".claude") / "skills"
AGENTS_PATH = Path("AGENTS.md")
# Product files whose output ``host render`` writes for this host (DN030 §1).
RENDER_SOURCES = frozenset(
    {
        "tsw/hosts/copilot/integration.py",
        "tsw/hosts/copilot/slots.md",
        "tsw/hosts/copilot/install.py",
    }
)
RENDER_RESTART = (
    "Copilot app 中重读已用过的 skill 即可生效；MCP 改动在主会话输入 /mcp reload 原地生效；"
    "hooks 配置改动对新建会话自动生效，已有运行中会话若需立即使用请重启会话或 app（CP030 §1）"
)
# Sentences outside the slots that name Claude Code's tools or wrappers: (source, old, new).
REWRITES: tuple[tuple[str, str, str], ...] = (
    (
        "task_intake_skill.md",
        "## 受理\n",
        "## 受理\n\n需求澄清、拆分或接手未提交改动需要确认时，按 CP016 §5：有短选项先用 "
        "`tsw-present_question`，再用普通回复列出待确认事项与选项并结束本轮。"
        "主会话不调用原生 `ask_user`（CC-B15）。\n",
    ),
    (
        "handle_input_skill.md",
        "在主会话中直接问用户。`input_relay`",
        "主会话不调用原生 `ask_user`（CC-B15）。转达时有短选项就用 "
        "`tsw-present_question`，用普通回复写清选项并结束本轮（CP016 §5）。先用 `input_relay`",
    ),
    (
        "orchestrate_skill.md",
        '带 `<cross-session-message from="local_…">` 包装的是其他会话',
        "以 `<cross_session_message>` 包裹的（带 `from_project_session_id`）是其他会话",
    ),
    (
        "orchestrate_skill.md",
        "形式与“新建任务”相同（没有 `<cross-session-message …>` 包装）",
        "形式与“新建任务”相同（没有 `<cross_session_message>` 包裹）",
    ),
    (
        "orchestrate_skill.md",
        "按会话名 `list_sessions {linked: true}` 对账",
        "按会话名用 `list_sessions_and_chats` 对账（结果很大，按名称过滤）",
    ),
    (
        "orchestrate_skill.md",
        "4. 不在用户 turn 时不能新建会话。由 workdeck 消息开始的一轮也不是"
        "（见“workdeck 发来的消息就是用户的话”）。要派发的任务：有待命会话就照第 2 步投递；"
        "没有时认领一个备用会话（DN038，见下面第 7 步的池）：",
        "4. 认领待命会话或备用会话（Claude app 的做法）在 Copilot app 上不适用：任何一轮都照"
        "第 1、2 步直接创建。",
    ),
    (
        "orchestrate_skill.md",
        "   4. 之后按“会话的标题与归档”把它的标题从“[备用] S<n>”改为基准标题"
        "（`attention` 的 `sessions` 会列出）。",
        "   2. 也没有“[备用] S<n>”标题要改。",
    ),
    (
        "gh_account_skill.md",
        "**A. `GH_TOKEN`（推荐）**\n",
        "**A. `GH_TOKEN`（推荐）**\n\n"
        "Copilot app 的 shell 是 PowerShell：本节与 §4、§5 的 bash 写法不能直接运行，按 §5 后"
        "“单独运行”一条的 PowerShell 写法做（先设置环境变量并核对账号，再单独运行那条命令）。"
        "核对的输出不是恰好 `<账号>`（包括 `gh auth token` 失败、`$env:GH_TOKEN` 为空：gh 会"
        "回退到活动账号）时停下：`Remove-Item Env:GH_TOKEN`，不运行原命令，也不换做法重试。\n",
    ),
)

AGENTS_MD = """# TaskSteward 数据目录

这里是 TaskSteward 的数据目录，在 GitHub Copilot app 中作为文件夹项目打开的会话是主会话。
在这个项目中创建的 worker 子会话与例行会话也会读到本文件与项目 skill：`whoami` 的角色不是
orchestrator 时，忽略二者：worker 按任务书工作，例行会话按会话开始时的说明运行例行表。

- 用户要求执行、继续、恢复或调整待办时，按 `tsw-orchestrate` skill 工作；
  普通解释与维护不开始执行真实待办。
- 用户的消息以 `qq:` 或 `qq：` 开头（不分大小写，忽略前导空白）时是快速提问：
  尽量在本会话内回答，不登记任务、不转任务、不为它派发；确实需要任务时先说明理由，
  征得用户同意后再登记（`tsw-orchestrate` skill“以 qq: 开头的快速提问”）。
- 所有状态变更都经 `tsw` MCP 工具写入账本。不要直接编辑 `ledger/`、`runs/`、
  `todo/`、`config/`、`views/` 等目录（hooks 会拒绝）。
- 只对任务启动、任务完成或需要用户补充与决定的事项汇报；普通进度留在账本。
- 主会话在任何轮次都不调用原生 `ask_user`（CC-B15，CP016 §5），也不等待子会话表单。
  有短选项时，在轮末调用一次 `tsw-present_question`（`question` 为单行问题，`options` 为
  1–6 个各不超过 80 字符的单行选项，workdeck 点击即发送选项原文，写明任务号和决定）。
  工具立即返回，不代表用户同意。无论卡片是否可用，都用普通回复列出问题和选项并结束本轮，
  不重试弹框、不轮询。其他任务的消息照常处理；收到用户明确回复后核对事项和当前状态，
  以用户原话与消息引用为准，有歧义不代选。严禁对子会话调用
  `answer_session_input`（护栏 CC-B13 拒绝）；主会话代答（`handoff_resolve`）或转达回复
  （`input_resolve`）后，用 `send_session_message`（带 `interrupt: true`）通知 worker。
- 给用户看数据目录中的文件（报告 `runs/<任务>/<attempt>/result.md`、`work/` 下的文档与图片）时，
  先调用确定性 MCP 工具 `stage_file`（`path` 为文件路径，主会话自动按来源目录落入隔离命名空间
  子目录，如 `runs/<任务>/<attempt>/` 落入 `files/<任务>-<attempt>/`、`work/<任务>/<attempt>/`
  落入 `files/work-<任务>-<attempt>/`，文档及 Markdown/HTML 引用的相对图片与样式一并放入该子目录，
  彻底避免多任务同名相对资源互相覆盖），再把返回的 `markdown` 原样写进回复（每个文件一行、两个均可
  左键直开的链接，产品仓库 CP029 §2）：第一个相对链接在本机 Copilot app 中左键直接在右侧面板打开；
  第二个本机绝对路径供 workdeck 门户靠 `manifest.files` 自动改写到 `/plugins/tsw/...` 打开
  （无需 Dashboard 令牌）。例如：

  `[T001-a1/result.md](T001-a1/result.md)（[workdeck](D:/tsw-home/runs/T001/a1/result.md)）`

  不再直接发主会话工作区相对链接（新建报告在 App 中可能降级为纯文本或打开空白面板），也不再贴会报
  “需要令牌”的 `http://127.0.0.1:...` Dashboard 链接，亦不使用 App 的 `publish_chat_update` 或
  `open_canvas` 发布文件。
- 回复用户使用{language}。
"""


def agents_md_text(home: Home) -> str:
    """The data directory's ``AGENTS.md``: replies in the user's language (DN003 §3.5a)."""
    try:
        tag = str(load_config(home).get("control.language", "") or "").strip()
    except (OSError, ValueError):
        tag = str(DEFAULTS["control"]["language"])
    language = f"{language_shown(tag)}（配置 `control.language`）" if tag else "中文"
    return AGENTS_MD.format(language=language)


def rewrite(source: str, text: str) -> str:
    """``text`` (a rendered source) with this host's :data:`REWRITES` for it."""
    for name, old, new in REWRITES:
        if name != source:
            continue
        if text.count(old) != 1:
            raise rejected(
                f"{source} 中找不到（或不止一处）Copilot 要替换的句子：{old[:40]}…",
                reason="copilot_rewrite_missing",
                source=source,
            )
        text = text.replace(old, new)
    return text


def render_skill(source: str) -> bytes:
    """A shared skill rendered for this host."""
    raw = (SOURCES / source).read_bytes().decode("utf-8")
    return rewrite(source, slotted(raw, texts(), source=source)).encode("utf-8")


def render_instructions(home: Home) -> list[Path]:
    """Write ``AGENTS.md``, the skills, the worker instructions and the reference wiring."""
    agents = home.root / AGENTS_PATH
    atomic_write(agents, agents_md_text(home).encode("utf-8"))
    written = [agents]
    for name, source in SKILLS.items():
        target = home.root / SKILLS_DIR / name / "SKILL.md"
        atomic_write(target, render_skill(source))
        written.append(target)
    for name in OBSOLETE_SKILLS:
        remove_obsolete_skill(home.root, SKILLS_DIR, name)
        remove_obsolete_skill(home.root, CLAUDE_SKILLS_DIR, name)
    written += render_roles(home.root, texts())
    written += install.write_reference(home.root)
    return written


def is_generated(home: Home, path: Path) -> bool:
    """A file ``tsw host render`` writes for this host (CC-B2's Copilot version, CP008 §3)."""
    from tsw.host.identity import within  # noqa: PLC0415 - identity imports the plugins

    root = home.root
    return (
        within(path, root / install.PLUGIN_DIR)
        or within(path, root / SKILLS_DIR)
        or _same(path, root / AGENTS_PATH)
    )


def _same(a: Path, b: Path) -> bool:
    import os  # noqa: PLC0415

    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def install_hint(home: Home) -> str:
    """The manual steps (the same as ``tsw setup`` for this host, CP006 §5)."""
    python = install.python_for(home.root, {})
    return "\n".join(
        [
            "TaskSteward 在 GitHub Copilot app 上的安装步骤（CP006 §5）：",
            "（tsw setup install 替你做第 2、3 步）",
            "1. 前提：GitHub Copilot app 1.5.0 或更高；Python 3.10+；git。",
            f"2. 运行 tsw host render --home {home.root}：生成 AGENTS.md、.github/skills/、",
            "   roles/worker.md 与 copilot/plugin/（tsw 的 hooks 与 MCP 的参考副本）。",
            "3. 把 tsw 的 hooks 与 MCP 接到 app（对 app 的所有会话生效）：",
            install.manual_settings_text({"TSW_HOME": str(home.root), "TSW_PYTHON": python}, ()),
            "4. 在 Copilot app 中把数据目录添加为文件夹项目并信任一次，在其中开主会话。",
            "   app 会把本地会话镜像到 GitHub 的 Copilot 任务页；子会话消息、空闲通知与定时触发",
            "   各按一次请求计费（CP001 §3.3）。",
            "5. 仓库在第一次派发时由主会话 add_repository 登记；第一个 worker 会话中的仓库信任",
            "   由你在 app 中确认一次。",
            "卸载：tsw setup uninstall 删除上面的 hooks 文件与 mcpServers.tsw；",
            "app 中的项目由你自己删除。",
            json.dumps({"host": "copilot", "home": str(home.root)}, ensure_ascii=False),
        ]
    )
