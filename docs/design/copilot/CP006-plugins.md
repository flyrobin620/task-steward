# CP006 Copilot 插件：插件包、render、宿主文字、常驻进程与安装

- 状态：已确认（T504 r2，决定 [0008](../../decisions/0008-guardrails-own-data-and-tools-only.md)；原 T404/T406 实现记录保留于 §6）
- 实现：[DN006 插件层](../DN006-plugin-layer.md) · 宿主无关的核心改造：[DN049](../DN049-host-neutral-core.md)
- 相关：[CP001](CP001-sessions-and-hooks.md) · [CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · [CP008 护栏](CP008-guardrails.md) · Claude Code 的对应文档 [CC006](../claude-code/CC006-plugins.md)

## 1. 用户级接线与参考副本

tsw 在 GitHub Copilot app 中通过**用户级配置**提供 MCP 注册与 hooks，对 App 的每个会话生效：worker 在 App 建的 worktree 中运行，那里只有仓库自己的文件，不能靠仓库中的 `.github/hooks` 或 `.mcp.json`（不改目标仓库）。早期的插件包方案（`plugin.json` + `hooks/tsw-hook.ps1`）已在 T406 弃用并归入附录 A。

- **生成参考副本而不提交**：`tsw host render` 把参考副本写入数据目录 `copilot/plugin/`（只由 tsw 写入，受 `CC-B2` 保护），写绝对路径：运行 render 的 Python、产品检出中的 `plugin/bin/tsw_launch.py`、数据目录。仓库中不另建 Copilot 插件包目录（DN049 §5.1）。

| 生成 / 写入的文件 | 内容 |
| --- | --- |
| `copilot/plugin/hooks.json` → `<COPILOT_HOME>/hooks/task-steward.json` | CP012 §2.1 注册的事件；`preToolUse` 与 `postToolUse` 已在桌面 App 1.8.0 实测通过并默认启用原生 `matcher`（`TSW_COPILOT_NATIVE_MATCHER=0` 可回退）；因桌面 App 1.8.0 对 `exec`/`args` 启动失败与非零退出为 fail-closed，继续保留内联 PowerShell 故障放行兜底包装（异常或空输出一律打印 `{}` 并退出 0） |
| `copilot/plugin/mcp.json` → `<COPILOT_HOME>/mcp-config.json`（仅 `mcpServers.tsw`） | MCP server `tsw`：`<python> -X utf8 <检出>/plugin/bin/tsw_launch.py mcp`，环境 `TSW_HOST=copilot`、`TSW_REPO=<检出>`、`TSW_HOME=<数据目录>`；用户的其他 MCP 服务器原样保留，改动前先备份 |

- **安装与更新**：`tsw setup install` 的用户设置步骤与 `tsw host render` 后的 `update_plugin` 把参考副本同步进 `<COPILOT_HOME>`（缺省 `~/.copilot`）；卸载只移除 `hooks/task-steward.json` 与 `mcpServers.tsw`（DN009 §7）。不写 App 的任何权限设置（CP008 §4）。
- **静默放行**：Copilot 的 `preToolUse` 命令 hook 在进程异常或非零退出时为 fail-closed（拦下工具），超时为 fail-open（放行）。入口捕获一切异常并输出 `{}`（DN008 §8 第 2 条）；切到 `exec`/`args` 以桌面探针确认启动失败仍能放行为验收前提，否则保留不依赖该解释器的内联薄壳兜底（CP008 §5）。MCP 启动失败照旧报错退出。

## 2. render 生成的说明

`tsw host render` 在 `host_integration: copilot` 时生成（来源与 Claude 相同，按 DN049 §3.5 的槽位渲染）：

| 数据目录中的文件 | 来源 | 对应 Claude 的 |
| --- | --- | --- |
| `AGENTS.md` | 与 `CLAUDE.md` 同一份来源 | `CLAUDE.md` |
| `.github/skills/tsw-orchestrate/SKILL.md` 等主会话 skill（`handle-input`、`task-intake`、`gh-account`、渠道 skill） | `tsw/host/*_skill.md` | `.claude/skills/<名>/SKILL.md` |
| `roles/worker.md` | `plugin/roles/worker.md` 的 Copilot 渲染 | 同名文件的 Claude 渲染 |
| `copilot/plugin/**` | §1 | 插件目录 `plugin/` |

不生成：`.claude/settings*.json` 与 Claude 的允许规则（Copilot 没有对应机制，CP008 §4）；`tsw-update` skill 的 Claude 专用步骤由 Copilot 的槽位替换。一个数据目录只有一个主宿主（DN049 §3.7）：从 Claude 改为 Copilot 时，render 删除自己以前生成、现在不再生成的 Claude 文件（按 render 记录的清单，不删用户的文件）。

skill 的目录：App 1.5.0 的运行时读 `.claude/skills/` 与 `.github/skills/`（T403 H1）；render 写 `.github/skills/`，同时清理 `.github/skills/orchestrate` 与 `.claude/skills/orchestrate` 中残留的旧主会话 skill（以数据目录根为边界逐级校验无符号链接/目录联接，仅在确认 `SKILL.md` 为 tsw 生成时删除并在目录为空时删目录；无法确认归属或遇到链接时保留并提示用户），避免遮蔽 App 内置的 `/orchestrate`。第 3 步实测主会话能看到。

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
2. render 数据目录，并同步用户级 hooks 与 MCP 配置进 `<COPILOT_HOME>`（§1）。
3. 请用户在 App 中把数据目录添加为**文件夹项目**并信任（一次），在其中开主会话。告知：App 把本地会话镜像到 GitHub 的 Copilot 任务页（CP001 §3.3 第 1 条），每次唤醒按一次请求计费（第 2 条）。
4. 仓库在第一次派发时由主会话 `add_repository` 登记（CP010 §1）；第一个 worker 会话中的仓库信任由用户确认一次（CP010 §3 第 2 条）。
5. 卸载：移除 `<COPILOT_HOME>` 中 tsw 的 hooks 文件与 `mcpServers.tsw`（§1）；数据目录项目与仓库项目由用户在 App 中删除（tsw 不删 App 的项目）。

**项目脚本不用**：`.github/github-app.yml` 的 `session.create` / `session.archive` 脚本要改每个目标仓库，并需要用户在 App 中接受，`session.create` 在仓库信任之前不运行（实测）；App 项目设置中的 setup / archive 脚本只在本机，tsw 不依赖它们。worktree 由 tsw 用 `get_session` 登记，证据在执行目录，归档前的检查由 tsw 做（DN049 §3.2 第 7 条）。

## 6. 第 3 步的实现记录（T406）

实现在 `tsw/hosts/copilot/`（DN049 §5.1），注册表 `tsw/plugins/registry.py` 加一行 `tsw.hosts.copilot`。T406 落地情况与 T504 r2 演进边界记录如下：

1. **用户级 hooks 与 MCP 配置，不装插件包**（§1 的现行方案，早期插件包方案已归入附录 A）：App 的运行时从 `<COPILOT_HOME>/hooks/*.json` 读个人 hooks（运行时 1.0.122 的更新说明：“Load personal hooks from ~/.copilot/hooks”），从 `<COPILOT_HOME>/mcp-config.json` 读个人 MCP；插件包的目录格式最近改过（hooks 只在 `com.github.copilot/` 下读取），本地目录安装已标为弃用。tsw 写自己的 `hooks/task-steward.json`，在 `mcp-config.json` 中只加或改 `mcpServers.tsw`（先备份，用户的其他服务器不动）；不写 App 的任何设置。`COPILOT_HOME` 缺省为 `~/.copilot`。
2. **render 写参考副本**：`copilot/plugin/hooks.json` 与 `mcp.json`（不生成 `plugin.json` 与 `tsw-hook.ps1`）。`tsw setup install` 的“用户设置”一步（在数据目录建好之后）把它们装进 `COPILOT_HOME`；“插件”一步对这个宿主没有动作，前提检查找 App 的可执行文件（`%LOCALAPPDATA%\Programs\GitHub Copilot\github.exe`，再找 PATH 中的 `github`），版本低于 1.5.0 时 `check` 给出警告（§5 第 1 条）。`tsw host render` 之后 `update_plugin` 把已安装的副本更新为参考副本（只在 tsw 的 MCP 已安装时）；`installed_copies` 与会话开始时的提示报告两者是否一致。卸载只删除 tsw 的 hooks 文件与 `mcpServers.tsw`。
3. **包装脚本内联在 hook 命令中**：每个事件的 `powershell` 命令是一行 PowerShell（同时给出 `bash` 写法），把 hook 输入交给 `<python> -X utf8 <检出>/plugin/bin/tsw_launch.py guard <事件> --host copilot --fallback {}`，输入输出都按 UTF-8；Python 不存在、检出移走、非零退出或没有输出时输出 `{}` 并退出 0。不单独放 `tsw-hook.ps1`：脚本文件本身被删除或移走时 App 的 `preToolUse` 会拦下所有工具（fail-closed）。命令中设 `TSW_HOME` 为数据目录，hooks 与批量调用的分派都按它找数据目录。
4. **跳过与 tsw 无关的调用（T504 r3/r4 实测落地）**：T406 既有实现因当时误判 App 无 matcher，对 `preToolUse` 100% 进 Python、`postToolUse` 与 `preMcpToolCall` 在 PowerShell 层做正则过滤。T504 r4 在真实桌面 App 1.8.0 隔离探针后已正式落地：① `preToolUse` 与 `postToolUse` 默认启用原生 `matcher`（CP008 §3、CP012 §2.1，`TSW_COPILOT_NATIVE_MATCHER=0` 可紧急回退），使只读、搜索、Shell 与普通 MCP 工具在 `preToolUse` 上 **0 进程启动**（`postToolUse` 仅对 `workiq-fetch` 与 `ask_user` 触发），同时保留 PowerShell 内同列表过滤兼容旧运行时；② `exec`/`args` 实测缺失可执行文件与退出码 2 均为 fail-closed，按 DN008 §8 故障放行要求继续保留内联 PowerShell 兜底包装（CP008 §5）；③ 经 `new`/`/mcp reload`/`resume` 实测 MCP 进程环境变量 100% 准确后已移除 `preMcpToolCall` 注册（彻底消除所有 MCP 调用的 PowerShell 启动；codec 与 `call_identity` 保留旧版 `_meta` 兼容）。
5. **槽位文字**：52 个槽位的 Copilot 文字在 `tsw/hosts/copilot/slots.md`。共用来源中槽位之外还有几句 Claude 的写法（`<cross-session-message>` 包装、`list_sessions {linked: true}`、“不在用户 turn 时不能新建会话”），由 `integration.py` 的 `REWRITES` 逐句替换；某句在来源中找不到时 render 失败，不会把 Claude 的写法漏进 Copilot 的 skill。需要新槽位而不是替换句子时，按 DN049 §5.2 另开核心任务。
6. **会话提问**：worker 先经 `tsw-ask_user` 落账，再用 App 原生 `ask_user`，`postToolUse` 捕获答复（CP016 §4）。主会话不弹原生表单，用 `tsw-present_question` 展示短选项、普通回复结束本轮（CP016 §5、§6.1）。
7. **词表**：`create_session`、`send_session_message`、`rename_session`、`archive_session`、`get_session`、`save_session_automation`（删除为 `{"clear": true}`）、`workiq-fetch`；App 没有对应工具的 `detach_session`、`clear_session`、`change_directory` 在词中写明“没有此工具”（能力已关掉，核心不应请求它们）。
8. **默认配置**（`tsw init --host copilot`）：主会话、worker、例行会话都用 `copilot-app`，模型 `gpt-6.1-sol`（阶段 0 实测 `kickoff.model` 接受），关掉预启动与备用会话池，`update.auto_on_app_close` 为 false（不识别 App 的退出，§4）。
9. **链接**：App 打不开指向本机绝对路径的 Markdown 链接（CP001 §5 的 V4），替代 §3 表中“App 中 Markdown 文件链接能否打开见 V4”的写法。T439 起主会话与 worker 用 `stage_file` 同步文件及相对图片到本会话 `files/`，每个文件给 `files/` 相对链接（App 左键直开）与本机绝对路径（workdeck 门户自动改写打开），见 [CP029](CP029-outputs-in-work-dir.md)（T406 / T424 的 Dashboard http 链接做法归档在 CP029 附录 A）。

## 附录 A：早期插件包方案存档（P-5）

T404 初版设计曾拟在 `copilot/plugin/` 生成完整 Copilot 插件包（`plugin.json`、`.mcp.json`、`hooks/hooks.json`、`hooks/tsw-hook.ps1`）并以插件方式安装。T406 实现时核实：Copilot 运行时已将本地目录插件安装标为弃用且插件目录结构调整，同时官方明确支持用户级 `<COPILOT_HOME>/hooks/*.json` 与 `<COPILOT_HOME>/mcp-config.json`；独立脚本 `tsw-hook.ps1` 一旦被移动或删除还会因 fail-closed 拦下所有工具。因此自 T406 起改采 §1 的用户级配置与内联兜底方案，不再生成 `plugin.json` 与 `tsw-hook.ps1`。
