# CP006 Copilot 插件：插件包、render、宿主文字、常驻进程与安装

- 状态：设计草案（T404，待用户确认）
- 实现：[DN006 插件层](../DN006-plugin-layer.md) · 宿主无关的核心改造：[DN049](../DN049-host-neutral-core.md)
- 相关：[CP001](CP001-sessions-and-hooks.md) · [CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · [CP008 护栏](CP008-guardrails.md) · Claude Code 的对应文档 [CC006](../claude-code/CC006-plugins.md)

## 1. 插件包

tsw 的 Copilot 插件提供 MCP 注册与 hooks，**用户级**安装，对 App 的每个会话生效：worker 在 App 建的 worktree 中运行，那里只有仓库自己的文件，不能靠仓库中的 `.github/hooks` 或 `.mcp.json`（不改目标仓库）。

- **生成而不提交**：插件文件由 `tsw host render` 生成到数据目录 `copilot/plugin/`（只由 tsw 写入，会话写入被护栏拒绝），写绝对路径：运行 render 的 Python、产品检出中的 `plugin/bin/tsw_launch.py`、数据目录。仓库中不另建 Copilot 插件包目录（DN049 §5.1）。

| 生成的文件 | 内容 |
| --- | --- |
| `copilot/plugin/plugin.json` | 插件清单：名称 `task-steward`、版本为产品提交、指向下面两个文件 |
| `copilot/plugin/.mcp.json` | MCP server `tsw`：`<python> -X utf8 <检出>/plugin/bin/tsw_launch.py mcp`，环境 `TSW_HOST=copilot`、`TSW_REPO=<检出>`、`TSW_HOME=<数据目录>` |
| `copilot/plugin/hooks/hooks.json` | CP012 §2.1 注册的事件，命令为下一行的包装脚本（不直接启动 Python） |
| `copilot/plugin/hooks/tsw-hook.ps1` | 用系统自带的 PowerShell 运行：启动 `<python> -X utf8 <检出>/plugin/bin/tsw_launch.py guard <事件> --host copilot`，把 hook 输入原样交给它；Python 不存在、无法启动、非零退出或没有输出时，输出 `{}` 并退出 0（放行） |

- **安装**：`install_plugin` 把 `copilot/plugin/` 安装为用户级插件；`update_plugin` 在 render 后让 App 运行的副本跟上（与 CC012 §1 同一职责）。Copilot 插件的安装命令、App 是否加载用户级插件、加载时机都在第 3 步实测（CP001 §4 V1）。实测不成立时的备选：写用户级配置（`COPILOT_HOME` 下的 hooks 与 MCP 配置，T403 在 CLI 中实测无需信任即运行），安装前向用户说明并备份（DN009 §7）。
- **静默放行**：Python 被删除或移动时 `tsw_launch.py` 根本不会运行，所以 hooks 的放行由不依赖它的包装脚本 `tsw-hook.ps1` 兜底；Python 能启动但找不到 tsw 运行时时由启动器输出放行（DN049 §3.4）；两种情况都输出 `{}` 并退出 0。MCP 启动失败照旧报错退出（会话中看得到 tsw 工具不可用）。Copilot 的 `preToolUse` 出错会拦下工具（fail-closed），所以这条比 Claude 更重要，第 3 步为它写专门的 surface 测试。

## 2. render 生成的说明

`tsw host render` 在 `host_integration: copilot` 时生成（来源与 Claude 相同，按 DN049 §3.5 的槽位渲染）：

| 数据目录中的文件 | 来源 | 对应 Claude 的 |
| --- | --- | --- |
| `AGENTS.md` | 与 `CLAUDE.md` 同一份来源 | `CLAUDE.md` |
| `.github/skills/orchestrate/SKILL.md` 等主会话 skill（`handle-input`、`task-intake`、`gh-account`、渠道 skill） | `tsw/host/*_skill.md` | `.claude/skills/<名>/SKILL.md` |
| `roles/worker.md` | `plugin/roles/worker.md` 的 Copilot 渲染 | 同名文件的 Claude 渲染 |
| `copilot/plugin/**` | §1 | 插件目录 `plugin/` |

不生成：`.claude/settings*.json` 与 Claude 的允许规则（Copilot 没有对应机制，CP008 §4）；`tsw-update` skill 的 Claude 专用步骤由 Copilot 的槽位替换。一个数据目录只有一个主宿主（DN049 §3.7）：从 Claude 改为 Copilot 时，render 删除自己以前生成、现在不再生成的 Claude 文件（按 render 记录的清单，不删用户的文件）。

skill 的目录：App 1.5.0 的运行时读 `.claude/skills/` 与 `.github/skills/`（T403 H1）；render 写 `.github/skills/`，第 3 步实测主会话能看到。

## 3. 宿主文字：槽位与词表

槽位（DN049 §3.5）里 Claude 的写法在 Copilot 中的替代：

| 槽位中的 Claude 写法 | Copilot 的写法 |
| --- | --- |
| `start_session` + `attempt_reconcile`（CC010 §2） | `create_session` + `get_session`，回执带 `worktree`（CP010 §2） |
| `mcp__ccd_session_mgmt__send_message`（唤醒、投递、转发） | `send_session_message` |
| `wrap_up` 的 `ask`、`actions`、`blocked` | App 的 `ask_user` 工具（会话内提问，选项即按钮）；没有等待标记时账本中的待答问题即状态 |
| `update_plan` 任务列表 | 不用 |
| `CronCreate`（例行会话） | `save_session_automation`（CP019） |
| `set_session_title` / `archive_session` | `rename_session` / `archive_session`（注意归档删除 worktree，CP013） |
| `request_directory` 与相对会话目录的文件链接（`../result.md`） | 不用；给 Dashboard 的产出链接（DN029），App 中 Markdown 文件链接能否打开见 CP001 §4 V4 |
| 待命、预启动、备用会话的段落 | 删除（Copilot 不做预启动，没有备用会话池，CP010 §2） |
| `side-sessions-event` | `<system_notification>` 的 idle 通知（CP013） |

词表（DN049 §3.6）给出 `routine.py`、`spares.py`、`chat_watch.py`、工具描述中用到的工具名的 Copilot 写法（同上表）；`session_markers` 为 `COPILOT_AGENT_SESSION_ID`（`tsw/direct.py` 判断“在宿主会话中”）。

## 4. 不依赖 MCP 与 hooks 拉起的常驻进程

App 退出时 MCP 与 hooks 拉起的子进程全部被结束，不能脱离 App 的 job（CP001 §3.2 第 7 项）。

- hooks 与 MCP 只做检查与记账，不拉起需要活过这一轮的进程。
- 需要常驻的只有 Dashboard，它已经是操作系统的计划任务服务（DN022 §1，`tsw dashboard install`），与宿主无关，照旧。
- 自我更新（DN030）中由会话拉起的后台步骤（例如重启 Dashboard）已经交给 Dashboard 服务（DN022 §1），核心的这些步骤在第 2 步经宿主接口调用（DN049 §3.9）；第 3 步只实现 Copilot 插件一侧的接口，并在 Copilot live 场景中确认没有依赖会话进程存活的步骤。DN033（关闭宿主应用时自动更新）：第 3 步实现 `app_process()`（App 的进程名）时开启，没有把握识别 App 的退出时声明 `update_on_app_close=false`，功能关掉（DN049 §3.9）。

## 5. 安装与项目

`tsw setup` 的 Copilot 步骤（DN009，第 3 步实现）：

1. 前提：Copilot app 1.5.0 或更高；CP001 的版本基线以外的版本给出警告。
2. 安装插件（§1），render 数据目录。
3. 请用户在 App 中把数据目录添加为**文件夹项目**并信任（一次），在其中开主会话。告知：App 把本地会话镜像到 GitHub 的 Copilot 任务页（CP001 §3.3 第 1 条），每次唤醒按一次请求计费（第 2 条）。
4. 仓库在第一次派发时由主会话 `add_repository` 登记（CP010 §1）；第一个 worker 会话中的仓库信任由用户确认一次（CP010 §3 第 2 条）。
5. 卸载：移除插件；数据目录项目与仓库项目由用户在 App 中删除（tsw 不删 App 的项目）。

**项目脚本不用**：`.github/github-app.yml` 的 `session.create` / `session.archive` 脚本要改每个目标仓库，并需要用户在 App 中接受，`session.create` 在仓库信任之前不运行（实测）；App 项目设置中的 setup / archive 脚本只在本机，tsw 不依赖它们。worktree 由 tsw 用 `get_session` 登记，证据在执行目录，归档前的检查由 tsw 做（DN049 §3.2 第 7 条）。
