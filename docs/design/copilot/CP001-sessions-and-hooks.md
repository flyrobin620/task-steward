# CP001 GitHub Copilot app 宿主：范围、能力对照与阶段 0 探针

- 状态：已确认（T404）；实现：第 2 步核心改造（T405，[DN049](../DN049-host-neutral-core.md)），第 3 步 Copilot 插件（T406）；§7 测试槽位：已确认（T420）
- 日期：2026-12-04
- 实现：[DN001 总体架构](../DN001-architecture.md) · [DN006 插件层](../DN006-plugin-layer.md)
- 相关：[CP006 插件与 render](CP006-plugins.md) · [CP008 护栏](CP008-guardrails.md) · [CP010 会话](CP010-sessions.md) · [CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · [CP013 会话适配器](CP013-session-adapter.md) · [CP019 例行会话](CP019-routine.md) · [CP004 Copilot CLI 评审器](CP004-reviewer.md) · Claude Code 的对应文档 [CC001](../claude-code/CC001-sessions-and-hooks.md)

## 1. 范围

本组文档（CP001、CP006、CP008、CP010、CP012、CP013、CP019）是 GitHub Copilot 桌面 app（下称 App）作为主宿主时的实现设计：主会话在 App 中打开数据目录，worker 是 App 的子会话，hooks 与 tsw 的 MCP 由 tsw 的 Copilot 插件提供。评审器不在本组范围内（仍是 direct 的一次性会话，可以选 `copilot-cli`，见 [CP004](CP004-reviewer.md)）。

宿主无关的部分（接口、宿主建的 worktree 的接管、按调用取身份、护栏与宿主解析的分离、按宿主渲染、测试按宿主拆分）在 [DN049](../DN049-host-neutral-core.md)，由第 2 步实现；本组文档只写 Copilot 插件要做的事，由第 3 步实现，只改 DN049 §5.1 列出的目录。

依据：T403 报告（App 1.5.0 的静态文本、App 数据库的只读查询、Copilot CLI 1.0.117-2 的实测）与本文 §3 的阶段 0 App 探针。

## 2. 能力对照

按 Claude app 宿主实际用到的能力（CC010、CC012、CC013、CC019）逐项对照。证据：【探针】为 §3 的 App 实测，【T403】为 T403 报告的静态或 CLI 证据。

| Claude app 宿主的做法 | Copilot app | 证据 | 设计中的处理 |
| --- | --- | --- | --- |
| 主会话在数据目录打开，读 `CLAUDE.md` 与项目 skill | 数据目录登记为文件夹项目，主会话是其中的会话；读 `AGENTS.md`、`.github/copilot-instructions.md` 与项目 skill | 【探针】`home` 项目；【T403】H1 | CP010 §1、CP006 §2 |
| `start_session`（cwd、名称、模型、权限、prompt） | `create_session`：`project_id`、`name`、`workspace_type`、`kickoff.prompt` / `mode` / `model` / `permission_mode`、`coordinate_with_creator`、`notify_on_idle`；**没有目录参数** | 【探针】P1、P6 | CP010 §2 |
| worker 在 tsw 建的 worktree 中启动 | 不能指定目录；仓库项目用 `workspace_type: "worktree"` 由 App 建 worktree，`get_session` 返回路径与分支，tsw 登记（方案 B） | 【探针】P6 | DN049 §3.2、CP010 §2 |
| 只有用户本人的 turn 能建会话（`dispatch_window`） | 非用户 turn（子会话消息唤醒的一轮）中 `create_session` 成功 | 【探针】P1 第 8 步 | `dispatch_window=false`：不需要预启动 |
| 新目录第一次使用要用户确认信任 | 新仓库第一次被会话使用时，子会话中出现仓库信任卡片，只有用户能确认，确认前 kickoff 挂起 | 【探针】P6 | CP010 §3 |
| 会话 ID 在 MCP 进程环境（`CLAUDE_CODE_HOST_SESSION_ID`） | MCP：每个会话一个进程，环境 `COPILOT_AGENT_SESSION_ID` 正确；`preMcpToolCall` 的 `metaToUse` 可注入 `_meta`。hooks：只能用输入中的 `sessionId`（hook 进程环境中的会话 ID 不对） | 【探针】P1、P3 | CP012 §2 |
| hooks：注入、拦截、Stop | `sessionStart`、`userPromptSubmitted` 注入生效；`preToolUse` 拒绝生效；`agentStop`、`sessionEnd`（退出时不可靠）；另有 `preMcpToolCall`、`permissionRequest`、`postToolUse` | 【探针】P1、P5 | CP012 §2、CP008 |
| worker 用 `send_message` 唤醒主会话 | `send_session_message`（任何会话 ID）与 `notify_on_idle`，主会话在非用户 turn 中处理 | 【探针】P1 第 8 步 | CP013 |
| 会话内定时（`CronCreate`） | `save_session_automation`（`every_minutes` 等）在同一会话中唤醒 | 【探针】P2 | CP019 |
| 改名、归档（归档不删目录） | `rename_session`；`archive_session` 删除 App 建的 worktree，保留分支与提交 | 【探针】P6 | DN049 §3.2 第 7 条、CP013 |
| MCP / hook 拉起的后台进程 | App 退出时全部被结束，不能脱离 App 的 job | 【探针】第 7 项 | CP006 §4 |

## 3. 阶段 0 App 探针（T404，F-T403-1）

### 3.1 环境

- Copilot app 1.5.0；会话运行时 `copilot-agent` 1.0.115-7，补测期间 App 升级为 1.0.119-3（子会话 t404-wb3）；Windows 11；主会话模型 `gemini-4-neon`（服务端选择），子会话按 `kickoff.model` 为 `gpt-6.1-sol`。
- 隔离：只在任务执行目录 `work/T404/a1/probe/` 中进行：`home`（模拟数据目录的文件夹项目）、`repo` 与 `repo2`（临时 git 仓库，只在本机，没有远程）、`wt-c`（手工建的 worktree，方案 C）。两个项目各带只对自己生效的 `.github/hooks/probe.json`、`.mcp.json`（探针 MCP `tswprobe`）与 `.github/github-app.yml`（记录脚本）。没有改用户的 `~/.copilot` 设置、tsw 数据目录与真实仓库。
- 用户在 App 中添加 `home` 项目、开会话并粘贴提示语（P1–P4，2026-12-04 10:19–11:08）；补测 P5、P6（12:54–13:38）由主会话自己用 `add_repository` 登记仓库，用户只在子会话中确认了一次仓库信任。
- 证据在执行目录（不进仓库）：`probe/RESULTS.md`（逐项证据与日志行号）、`probe/logs/`、`probe/app-transcripts/`、`probe/GUIDE.md`（全部提示语）。

### 3.2 结果

| # | 探针项（F-T403-1） | 结果 | 结论与证据 |
| --- | --- | --- | --- |
| 1 | 主会话在 folder 项目中 `create_session` 建 worker；非用户 turn 中也能建；返回值与找回 | **通过** | 返回值是文本，带会话 ID（`Created session 't404-w1' (id: …) … Link to it with ghapp://sessions/<id>`）；子会话消息唤醒的一轮中建出 t404-w2；`list_sessions_and_chats` 能按名称找到（全部会话约 100 KB，要自己过滤）。folder 项目不能传 `workspace_type: "folder"`（报错），要省略 |
| 2 | B1：方案 B 与方案 C；`kickoff` 的 `permission_mode`、`model` | **通过** | 方案 B：`add_repository(path)` 直接登记本地仓库（不弹确认）；`create_session`（`workspace_type: "worktree"`）建 worktree，`get_session` 返回 `path` 与 `branch`；归档删除 worktree，保留分支、提交与 `refs/copilot/*`。方案 C：folder 项目中的会话按绝对路径写入另一 worktree、运行 git，无批准。`kickoff.model` 与 `kickoff.permission_mode: "auto"` 都生效。注意：基线是 `origin/<默认分支>`，不是本地分支；子会话会按 App 的提示调用 `rename_branch` 改分支名；新仓库要用户确认一次信任；仓库已属于另一个持久 Project 时不能用（“belongs to another Project”） |
| 3 | hooks（拒绝、注入）与 MCP；两个会话同时调用同一 MCP 时的身份 | **通过，有限制** | 注入与 `preToolUse` 拒绝生效（`Denied by preToolUse hook: …`）；每个会话一个 MCP 进程，环境中的会话 ID 正确，`preMcpToolCall` 注入的 `_meta` 各自正确；hook 进程环境的会话 ID 不对，只能用输入的 `sessionId`。**限制**：在项目信任之前启动的运行实例没有执行项目 hooks（第一次主会话、t404-wb3），resume 后才执行；hook 对整段工具参数可见（`create_session` 的 prompt 中出现标记也被拦） |
| 4 | `coordinate_with_creator` + `notify_on_idle` 回报，主会话在非用户 turn 中继续派发 | **通过** | 子会话消息以 `<cross_session_message>` 包裹（带 `from_session_id`、名称、分支），idle 通知为系统消息（“…is idle…; either id resolves”）；主会话在这一轮中建了下一个会话 |
| 5 | `save_session_automation` 每 10 分钟唤醒同一会话 | **通过** | 两次触发进入同一会话（10:44:20、10:55:55），提示以 `<session_automation>` 包裹；之后用 `{"clear": true}` 清除并核实 |
| 6 | App 重启后的恢复与待投递消息 | **部分** | 会话、hooks、MCP 恢复（MCP 换新进程，会话也会自己 shutdown / resume）；忙碌中的子会话被中断（`was_interrupted: true`）、不自动续跑，排队给它的 `send_session_message` 丢失 |
| 7 | MCP / hook 拉起的子进程能否在会话结束、App 退出后存活 | **不通过**（符合预期） | 会话空闲后子进程仍在，App 退出时全部被结束；`CREATE_BREAKAWAY_FROM_JOB` 报 `WinError 5`。与 CLI 1.0.117-2 相同 |

第 1、2 项通过，结论维持 T403 的“可行”，按方案 B 设计（CP010 §2）。

### 3.3 与设计相关的其他观察

1. **本地会话镜像到 GitHub**：每个会话都有 “Read-only remote session” 与 `github.com/copilot/tasks/<id>` 链接，文件夹项目也如此。数据目录的账本不在会话内容中，但会话的对话（任务书摘要、报告片段）会出现在镜像中；安装时告知用户（CP006 §5）。
2. **每次唤醒按一次请求计费**：子会话消息、idle 通知与定时触发都开始一轮，各计一次 premium request。例行会话的间隔与 Claude 相同（DN019），安装时写明费用。
3. **路径前缀**：hook 输入的 `cwd`、`COPILOT_SESSION_CWD` 与 `_meta` 中有 `\\?\` 前缀，`get_session.path` 没有；比较前规范化（CP012 §2）。
4. **同一工具在不同 hook 中名字不同**：MCP 工具在 `preToolUse` 中是 `<server>-<tool>`，在 `permissionRequest` 中是 `<server>/<tool>`，在 `preMcpToolCall` 中是 `toolName` 加 `serverName`；文件新建在 `preToolUse` 中是 `create`、编辑是 `edit` / `apply_patch`；shell 是 `powershell`（CP008 §3）。
5. **`preToolUse` 有两种输入形状**：逐个调用的 `{toolName, toolArgs, toolCallId}`（项目 hooks），与一次给出一批调用的 `{toolCalls: [{id, name, args}]}`（首个运行实例中观察到，不是探针自己的 hook 输出的）；codec 两种都要解析（CP008 §3）。
6. **凭据在 App 环境中**：App 的环境里有按 GitHub 主机与账号命名的变量保存凭据（名字中没有 TOKEN 字样）。tsw 的 hooks 与 MCP 不记录环境变量；需要记录时只用白名单（第一次探针按黑名单过滤，凭据被写进了探针日志，已在本地涂掉）。

### 3.4 清理

- 用户在 App 中删除临时项目 `home`、`repo`、`repo2` 与探针会话（T404 probe session、t404-w1、t404-w2、t404-w3；t404-wb3 已归档）。探针目录随执行目录保留到任务归档；`repo2` 中 App 留下的 `copilot-prewarm-*` worktree 与 `refs/copilot/*` 只在这个临时仓库中。
- 定时已清除；没有改用户设置；临时仓库没有远程，分支没有推送。

## 4. 待验证（第 3 步 live 场景中实测）

| 编号 | 假设 | 不成立时 |
| --- | --- | --- |
| V1 | 用户级安装的 tsw 插件的 hooks 与 MCP 在 App 的所有会话中生效，包括仓库信任之前启动的运行实例（探针只测了项目级 hooks；首个运行实例中观察到非项目来源的 hook 在运行，见 §3.3 第 5 条） | 规则强度降为 advisory，G-ACCEPT 增加写入范围核对（DN006 §7）；whoami 报告 `hooks: unseen` 时 worker 说明要求先结束一轮再继续（resume 后加载） |
| V2 | `create_session` 的 `base_branch` 接受本地分支（新 attempt 接手上一个 attempt 的分支） | worker 开工第一步在自己的 worktree 中 `git reset --hard <上一个分支>`（本地分支在所有 worktree 间共享），由 `attempt_start` 在任务书中给出 |
| V3 | `notify_on_idle` 可以关掉（例行会话每轮结束不唤醒主会话） | 例行会话用 `coordinate_with_creator: false` 创建；仍被唤醒时主会话忽略 `routine` 会话的 idle 通知（CP019） |
| V4 | Markdown 中指向执行目录文件的链接在 App 中能打开 | 报告与提问中只给 Dashboard 的产出链接（DN029），不给相对路径链接（CP006 §3） |
| V5 | 用户确认过一次信任的仓库，之后新建的 worker 会话不再弹信任卡片，且首个运行实例就执行 hooks | 每次派发后主会话提醒用户查看新会话；V1 的处理照旧 |

## 5. 版本基线与待验证项的实测（T406）

- 实现时的本机版本：GitHub Copilot app 1.6.2（`github.exe` 的产品版本），会话运行时 `copilot` 1.0.122-1。App 升级后重跑 `copilot-e2e`（`tools/live.py copilot-e2e`）。
- 运行时 1.0.122 的更新说明写明个人 hooks 从 `~/.copilot/hooks` 加载；阶段 0 的会话日志中，用户级的 hooks 文件在仓库信任之前启动的首个运行实例中就已执行（`sessionStart`、`userPromptSubmitted`），这是 V1 成立的先兆。tsw 因此用个人 hooks 与 MCP 配置接入（CP006 §6）。
- `copilot-e2e` 第一次运行（live-20261206T052041Z-8bd7d1）的发现：worker 以 `kickoff.mode: "autopilot"` 创建时，每结束一轮 App 就注入“You have not yet marked the task as complete…”自动续跑（至多 5 次，之后报 `autopilot_continuation_limit`），这些提示经 `userPromptSubmitted` 到达、没有包装；App 的系统提示还要求“需要人决定时用 ask_user”，worker 改用 App 内置的 `ask_user` 表单，用户的选择只作为工具结果返回，hook 记不下来。处理：会话改以 `interactive` 创建（CP010 §2），codec 把续跑提示认作非用户的话，worker 说明写明不用 App 的提问表单。同一次运行中已验证：`add_repository` 与 `host_project` 写入、`create_session` 建 worktree 并登记（`attempt.worktree_adopted`）、`whoami(binding)` 报到、任务书投递的确认（`attempt.delivery_confirmed`）、`rename_branch`、用户级 MCP 在 worker 中可用（`mcpConfigSource: user`）。
- 同一次运行的后半段：用户在会话中直接回复的答复被 hook 记下并由 worker 登记，自评审（`copilot-cli`）、推送、`submit`、主会话核验与用户验收都通过。另外发现：App 在用户输入的消息前后加 `<current_datetime>`、`<system_notification>` 等块，进入了登记的原话（codec 现在去掉它们）；`get_session` 的返回没有 `title`，`session_check` 拒绝了它；`rename_session` 只能改当前会话，worker 会话的标题无法维护（CP013）；因 `session_check` 失败，这次没有走到归档。
- V1（用户级 hooks 在所有会话中生效）：这次运行中成立。worker 会话只启动过一次，在用户确认仓库信任之后；tsw 的 `userPromptSubmitted` 与 `agentStop` 在主会话与 worker 中都执行了（账本中的 `input.session_message`、`worker.turn_ended`），MCP 来自用户级配置（`mcpConfigSource: user`）。
- 第二次运行（live-20261206T091823Z-68870b，构建 27369a5）：两个任务（T001 带一次提问，T002 不提问）在同一仓库项目中各自完成派发、App 建 worktree 与登记（`attempt.worktree_adopted`）、绑定标记关联（`attempt.session_seen`）、提问与答复（用户在会话中直接回复，hook 记下 `M-T001-1` 并由 worker 登记）、`copilot-cli` 自评审、推送、提交、主会话核验与用户验收。发现：App 还在用户消息后附加 `<app_user_message_source_json>` 与一段说明（codec 现在一并去掉）；`create_session` 的 `name` 是对账用的会话名，与 tsw 记下的标题不同，`session_check` 把它当作用户改过的标题，此后不再改名（改为 worker 给自己改名，见 CP013）。验收后的会话归档受 `sessions.archive_on_accept`（缺省为 false）控制，这次没有走到归档。

- 同一次运行的补充测试（构建 96e7bdd）：开启 `sessions.archive_on_accept` 后，T001、T002 的会话没有归档，`session_check` 返回 `hold`：worktree 中有运行测试留下的未跟踪 `__pycache__/`，归档会删除 worktree，tsw 按 DN049 §3.2 第 7 条暂不归档（护栏按设计生效；live 仓库此后带 `.gitignore`）。T003 的 worker 没有改名：主会话的绑定消息漏掉了改名的半句，worker 说明改为开工时自己改名。

- 同一次运行的最后一轮（构建 2ff148e，由运行 live 的会话用 `github session send` 代发用户消息）：T005 的 worker 开工时给自己改名为“T005 <任务书标题>”，与 tsw 记下的标题一字不差；用户验收后 tsw 给出改名，主会话请 worker 改为“[已验收] …”，`sessions.archive_on_accept` 为 false 时会话不归档、worktree 保留（任务归档时才归档）。此前开启 `archive_on_accept` 的一轮中，T001–T004 的会话在分支推送、`__pycache__` 清理后归档，App 删除了它们的 worktree。`copilot-e2e verify` 的 A1–A9 全部通过（`result.json`）。App 会把会话名截到约 40 个字符（“[已验收] T005 [copilot-repo] calc.py 加 mod”），之后 tsw 读到的名字与它的标题不同；验收后只剩归档，不影响结果，标题较长时的处理记在 F-T406-4 中。

| 编号 | 实测结果 | 证据与处理 |
| --- | --- | --- |
| V1 | 成立 | 两次运行中，用户级 hooks 与 MCP 在主会话与所有 worker 中生效，包括仓库信任确认之前创建、确认后才开始的首个运行实例（账本中的 `input.session_message`、`worker.turn_ended`、`attempt.session_seen` 都来自 tsw 的 hooks；App 记录 `mcpConfigSource: user`）。`HostCaps.enforcement` 保持 `enforced` |
| V2 | 成立 | 在仓库项目中以只在本地、比 `origin/main` 多一个提交的分支 `v2-probe` 为 `base_branch` 创建会话，新 worktree 的 HEAD 就是该提交（`V2.md` 存在）。接手上一个 attempt 时可以直接以它的分支为基线，不需要 worker 重置分支 |
| V3 | 成立 | `coordinate_with_creator: false` 且不设 `notify_on_idle` 时，探针会话结束一轮后创建者没有收到空闲通知。例行会话照 CP019 §1 创建，不唤醒主会话 |
| V4 | 不成立 | 指向本机绝对路径的 Markdown 链接在 App 中打不开。T406 时改为 Dashboard http 链接，T424 改为本机路径 + Dashboard http（右键 Open link）；T439 起改为用 `stage_file` 同步副本到本会话 `files/` 并给相对链接（App 左键直开）+ 本机绝对路径（workdeck 门户自动改写打开），见 CP029 |
| V5 | 成立 | 同一仓库项目中第二个任务（T002）的 worker 会话没有再出现仓库信任卡片 |

## 6. 在 Copilot app 上运行 live 测试（T406）

`copilot-e2e`（`tools/live/hosts/copilot.py`，场景 `tools/live/scenarios/copilot-e2e.json`）在本机的 Copilot app 中跑完整流程。真实：App、它的 hooks 与 MCP、运行的分支构建、评审器；模拟：GitHub（运行目录中的裸仓库 `origin.git`，交付只推送，不开 PR、不合并）。

1. **准备**（运行 live 的会话）：在已提交的检出中运行 `python tools/live.py --runs-dir <目录> copilot-e2e prepare`。运行目录不能放在当前会话的数据目录之内，惯例是 `%TEMP%\tsw-live-<任务>`。prepare 做这些事：
   - 克隆 HEAD 为分支构建 `build/`；
   - 以 `tsw init --claim-sessions --host copilot` 建数据目录 `home/`，并 render；
   - 建测试仓库 `repo/` 与裸仓库 `origin.git`，测试仓库带 `.gitignore`，另有只在本地的 `v2-probe` 分支供 V2 使用；
   - 登记场景中的任务，写出 `OPERATOR.md`。
2. **接线**：先运行 §7.8 的 `… copilot-e2e probe <运行>`。确认没有真实会话冲突并征得用户同意后，`… copilot-e2e wire <运行> --yes` 把这次运行的 hooks 写进 `~/.copilot/hooks/task-steward.json`，把 MCP 服务器 `tsw` 写进 `~/.copilot/mcp-config.json`。第一次接线时先把用户原有的 hooks 文件与 `mcpServers.tsw` 条目存到运行目录（之后重接不覆盖），两个文件都读过、备份后才写入。新会话自动加载新接线，已有会话的加载边界见 CP030 §1。
3. **只能由用户做的**：
   - 在 App 中把 `home/` 添加为文件夹项目并信任，在其中新建主会话，发出第一条消息；
   - 第一个 worker 会话出现仓库信任卡片时确认。同一仓库之后的会话不再出现（V5）；
   - V2、V3 的探针在不属于本运行的会话中做（`OPERATOR.md` 第 9 步）：本运行的主会话建未登记的会话会被护栏 CC-B9 拒绝。
4. **其余消息可以由运行 live 的会话代发**：派发、验收、归档用 `github session send` 发给主会话。T001 的 worker 先用 `tsw-ask_user` 落账，再弹原生 `ask_user` 单选框；在表单中选“只要 int”，不能用普通消息代替（CP016 §4）。
5. **运行中修复**：提交修复后运行 `… copilot-e2e rebuild <运行>`。它把运行的分支构建移到 HEAD，为测试数据目录重新 render，并给早先准备的测试仓库补上 `.gitignore`。之后请主会话重读 `tsw-orchestrate` skill；新建的 worker 会话就拿到新的说明。
6. **证据**：
   - 运行数据目录的账本（`tools/live.py` 的 `events`）；
   - 本运行的 `probe.json` 与槽位的 `drive.jsonl`，不读取 App 数据库或会话记录；
   - `… copilot-e2e verify <运行> --v1 … --v5 …` 写出 `result.json`：A1–A9 与 §7.8 的隔离检查共同决定 `passed`；另列可选的 A10、V1–V5 的观察（没给出的列在 `unobserved`，不算通过也不算失败）与账本中 V1 的证据 `V1_ledger`。A6 要求提交之后有主会话的技术验收（`task.accepted`）；A8 只核对没有会话丢失，越界写入被拒由 component 层覆盖（模拟）。
7. **清理**：
   - `… copilot-e2e unwire <运行>` 只删除仍指向本运行数据目录的 hooks 文件与 `mcpServers.tsw`，再放回接线前用户原有的 hooks 文件与 `tsw` 条目（`mcp-config.json` 中的其他服务器不动）；没有接线过的运行拒绝；
   - 用户在 App 中归档剩余会话、删除运行的项目；
   - App 建的 worktree 在 `~/.copilot/repos/copilot-worktrees/<仓库>/`，会话归档时由 App 删除。
8. **注意**：
   - 每次唤醒按一次请求计费（§3.3 第 2 条）；
   - 会话以 `interactive` 创建，不用 `autopilot`（CP010 §2）；
   - App 升级后重跑，并在 §5 记下版本；
   - 每次运行都新建 `home/` 与 `repo/`，用户每次都要添加项目、确认信任；无人值守的做法见 §7。

## 7. 无人值守的 live：两个测试文件夹槽位（T420）

§6 的每次运行都新建 `home/` 与 `repo/`，用户每次都要在 App 中添加项目、确认信任，还要建主会话、发第一条消息。本节让 `copilot-e2e` 复用两个固定路径的测试文件夹（**槽位**）：用户只在第一次登记槽位时确认一次信任，之后的运行从准备、派发、答复、验收到收尾都不需要用户操作。

### 7.1 可行性依据（T420 实测，App 1.6.2）

| # | 问题 | 结果 | 证据 |
| --- | --- | --- | --- |
| 1 | 信任按什么保存 | 按 App 项目（项目 ID）保存，项目按目录登记（`main_repo_path` 唯一）。仓库项目确认信任时一并接受“以后的配置变化”，之后不再询问。同一项目第二个会话不再出现信任卡片（§4 V5） | App 数据库的只读查询：项目表与按项目 ID 记录的信任表；T406 的 V5 |
| 2 | 能否不经用户在文件夹项目中建会话 | 能：App 的 chat（不属于任何项目，权限 `allow-all`）用 `create_session` 在文件夹项目中建会话并启动 `kickoff.prompt`，不弹确认（项目已信任时） | 探针：`github chat new` 发出的 chat 建出 `t420-probe-main`，kickoff 运行完毕 |
| 3 | 命令行能否直接建会话 | 不能用于本地项目：`github session new --repo` 只接受 GitHub 的 `OWNER/REPO`，本地路径或不存在的仓库静默失败（退出码 0，不建会话）；不带 `--repo` 只把提示填进首页输入框，不发送；`github open <目录> --new` 只打开草稿 | 实测与 `github <命令> --help` |
| 4 | 能否不经用户归档会话 | 能：chat 用 `archive_session` 归档任意会话；`github session status <ID> --json` 读回 `archived: true` | 探针 |
| 5 | 能否代替用户发消息、读状态 | 能：`github session send <ID> <消息>` 输出 `Message sent to <ID>.`，消息作为用户的话进入会话（T406 第二次运行由 hook 记下并登记）；`session status --json` 给出 `project_id`、`path`、`activity.status`（`busy` / `idle`）、`archived` | 实测，§5 |
| 6 | 仓库能否原地重置 | 能：项目只认目录；目录与 `.git` 保留，内容重置到固定基线（基线提交的作者、时间固定，SHA 每次相同），信任配置的散列不变 | 设计；第一次与第二次运行核对 |

### 7.2 槽位与目录

槽位根目录缺省为 `%LOCALAPPDATA%\tsw-live\copilot-slots`（`--slots-dir` 或 `TSW_LIVE_SLOTS` 改到别处；与运行目录相同，不能在当前会话的数据目录之内）：

| 路径 | App 中 | 跨运行 | 每次运行 |
| --- | --- | --- | --- |
| `home/`（槽位 1） | 文件夹项目：运行的数据目录，主会话所在 | 目录、项目 ID、信任 | 清空内容（保留目录本身），重新 `tsw init --claim-sessions --host copilot`、写配置、render、登记场景任务 |
| `repo/`（槽位 2） | 仓库项目：测试仓库 | 目录、`.git`、项目 ID、信任 | `main` 重置到基线、`git clean -fdx`；删除其他本地分支、`refs/copilot/*` 与标签，重建 `v2-probe`；`git worktree prune`。App 自己预热的 worktree（`copilot-prewarm-*`，游离 HEAD，不属于会话）保留；还有属于会话的 worktree 时拒绝重置 |
| `origin.git/` | 不是项目 | — | 删除后重建，推送基线（App 以 `origin/main` 为 worktree 基线） |
| `build/` | 不是项目 | 目录 | 移到当前 HEAD（`fetch` 后 `checkout --detach`，`clean -fdx`），路径不变，接线内容每次相同 |
| `slots.json`、`slots.lock` | — | 两个项目 ID、启动器 chat 的 ID、登记时间 | `slots.json` 记下当前运行；`slots.lock` 是持有槽位的运行（`prepare` 原子地创建、`finish` 删除），同一组槽位同时只有一个运行 |
| `runs/<runId>/` | — | 每次运行的清单、`OPERATOR.md`、`drive.jsonl`、`result.json`、收尾时复制的账本（`archive/ledger/`） | 新建 |

`home/` 中上一次运行的账本在下一次重置时删除，所以收尾（§7.4 第 6 步）先把它复制到 `runs/<runId>/archive/ledger/`，`verify` 与报告都读这份复制。

### 7.3 启动器 chat

App 的命令行不能在本地项目中建会话（§7.1 第 3 条），也不能归档会话，这两件事交给槽位登记时建的一个 chat（**启动器**，`github chat new`）：

- 它不属于任何项目，tsw 的 hooks 把它解析为无角色，一律放行；它不在任何运行的数据目录中，不是 tsw 的会话。
- `live.py` 用 `github session send` 给它发写好的指令（登记目录、建会话、归档会话），每条只做一件事；结果不看它的回答，而是用 `github project list --json` 与 `github session list/status --json` 读回核对。读回不符时停下报告，不自动重发（与 drive 的规则相同，结果未知的投递不重发）。
- 每条指令开始启动器的一轮，按一次请求计费（§3.3 第 2 条）；一次运行约 2 次（建主会话、收尾归档）。
- 启动器丢失（被用户归档或删除）时 `slots setup` 重新建一个，不影响两个项目与信任。

### 7.4 步骤

一次性（`python tools/live.py copilot-e2e slots setup`）：

1. 建槽位根目录、`home/`、带基线的 `repo/` 与 `origin.git/`，写 `slots.json`。根目录已存在、不是空目录又没有 `slots.json` 时拒绝，不把已有的文件夹或仓库当作槽位。
2. `github chat new` 建启动器，请它用 `add_repository` 登记 `home/` 与 `repo/`（App 不弹确认，CP010 §1）；从 `github project list --json` 按路径读回两个项目 ID。
3. 请启动器在两个项目中各建一个信任会话（`repo/` 用 `workspace_type: "worktree"`，与 worker 相同），kickoff 只回复 ok。
4. **用户**：在出现信任卡片的会话中确认信任（只此一次；实测只有 `repo/` 的会话出现卡片，文件夹项目 `home/` 的会话直接运行）。`setup` 轮询 `session status`（卡片待确认时有 `repository_trust`，`requires_user_consent: true`），两个会话都已运行完 kickoff 时记下登记完成，请启动器归档它们并读回。

每次运行（确认没有真实会话冲突、用户同意临时接线后 `python tools/live.py copilot-e2e run --yes`；也可以逐步运行下面的子命令）：

1. **检查**：没有别的运行持有槽位（`slots.lock`；上一次运行没有 `finish` 时停下）；`slots.json` 中的两个项目仍按原路径登记（`project list`）；两个项目中没有未归档的会话（上一次运行没有收尾时列出它们并停下，`--archive-leftovers` 请启动器归档后继续）；启动器存在。旧会话不归档就重置是危险的：它们的 hooks 与 MCP 仍指向同一个数据目录路径，被唤醒时会在新的账本中行动。
2. **重置与准备**：按 §7.2 重置；配置中 `repositories.copilot-repo.host_project` 直接写 `repo/` 的项目 ID（主会话不必再 `add_repository`）；登记场景任务。
3. **隔离检查与接线**：先运行 §7.8 的探针，通过后才按 §6 第 2 步接线（备份、写入）。
4. **建主会话**：请启动器在 `home/` 项目中 `create_session`（`name` 为 `<runId>-main`，`kickoff.mode: "interactive"`，`coordinate_with_creator: false`，kickoff 为“qq: 调用 whoami 与 lease_status”）；按名称从 `session list` 读回会话 ID，记入清单。
5. **drive**：按场景的 `drive` 规则等账本事件，发送前核对目标属于槽位项目、没有归档。派发、验收、开启归档用 `github session send` 发给空闲主会话；只有 T001 约定的问题已落账且绑定的 worker 正等表单时才用 `github session answer`，不把普通消息当表单答复。信任卡片或意外表单需要用户处理；投递结果未知时不重发。
6. **核对与收尾**：`verify`（A1–A10，与 §6 相同）；请启动器归档本运行仍未归档的会话（主会话与 worker），读回 `archived: true`；无论归档是否成功都拆线、复制账本、释放 `slots.lock`。改动槽位的步骤（`wire`、`rebuild`、`start`、`drive`、`finish`）只在本运行持有槽位时进行：结束了的运行只能 `verify`，不会归档后一个运行的会话或移动它的构建。查询会话状态时只有 App 回答“Session … not found”才算会话已不存在，其他失败停下报告。

### 7.5 主会话的第一条消息

主会话的 kickoff 由启动器写入，没有 App 的包装，tsw 的 hooks 与用户亲手输入的消息一样记录（Copilot 的 hook 输入不区分 kickoff 与输入，CP013）；`github session send` 发来的消息同样如此。在 live 中二者都代替用户说话，与 Claude 上经 workdeck 代发（`tools/live_drive.py`）相同。kickoff 只做无副作用的查询，派发等动作都由 drive 发出，所以第一条消息的来源不影响检查项。

### 7.6 做不到之处

1. **第一次信任**只能由用户在信任卡片中确认（§3.2 第 2 项）。App 升级改变了信任的判定、用户在 App 中移除了项目或删除了槽位目录时，`run` 在第 1 步或 drive 看到 `repository_trust` 时停下，重新 `slots setup` 并由用户再确认一次。
2. **接线是用户级的**：运行期间本机所有 Copilot 会话都经过 tsw 的 hooks（§6 第 2 步），所以每次运行接线、收尾拆线，不在两次运行之间保留。接线后新建的会话不需要重启 App 就加载新写入的 hooks 与 MCP 配置（§7.7）；`start` 仍核对账本中有主会话的租约，没有时报告 hooks 没有生效并停下（App 将来改变加载时机时，这一步要用户重启 App，不能无人值守）。
3. **启动器是模型**：它按指令调用工具，结果由 `live.py` 读回核对，不符时停下，不会悄悄出错，但可能需要重跑。
4. **App 重启或崩溃**：忙碌中的会话被中断、待投递的消息丢失（§3.2 第 6 项），drive 超时停下，这次运行作废，下一次运行照常重置。
5. **V2–V4 的观察**仍按 §6 在运行之外手动做（它们是 App 本身的性质，T406 已有结论）；V5 由 drive 记录的 `repository_trust` 自动观察。
6. **会话镜像**：每个会话的对话出现在 GitHub 的只读镜像中（§3.3 第 1 条），与 §6 相同。

### 7.7 实测记录

GitHub Copilot app 1.6.2，2026-12-07：

- `slots setup`：启动器 chat 用 `add_repository` 登记了两个槽位（App 不弹确认）。只有仓库项目 `repo/` 的信任会话出现信任卡片（`session status` 中 `repository_trust.requires_user_consent: true`），用户确认一次；文件夹项目 `home/` 的会话直接运行，没有卡片。
- 接线后**不需要重启 App**：启动器在接线之后新建的主会话第一轮就执行了 tsw 的 hooks（账本中它的 `controller.lease_acquired`），worker 也一样（`attempt.session_seen`、`worker.turn_ended`）。拆线后新会话不再经过 tsw 的 hooks。
- App 在仓库项目中预热 worktree（`copilot-prewarm-*`，游离 HEAD），第一次重置把它当成上一次运行的遗留而拒绝；改为保留它们（§7.2）。
- 第一次无人值守运行（live-20261207T110014Z-193a87，构建 6e5c938）：`verify` 的 A1–A9 与 A10 全部通过；drive 代发的 6 条消息（派发 T001、在 worker 中答复、验收 T001、派发 T002、验收 T002、开启验收后归档）都有 App 的投递回执，没有会话出现信任卡片（`unattended.needsUser` 为空，V5 自动记为成立）；收尾时启动器归档了主会话，worker 会话由 tsw 按 `sessions.archive_on_accept` 归档，接线已拆。从派发到全部归档约 40 分钟，用户没有操作。
- 第二次运行在 PR 的最终 head 上进行，结果见 T420 的报告与 PR。

### 7.8 原生表单与隔离运行时回归

- `gate` 的检查与分片、`live` 的 tsw 与 git 子进程不继承 `CLAUDE*`、`ANTHROPIC*`、`CODEX*`、`COPILOT*` 或 `GIT_CONFIG_*`。运行显式给出的测试环境最后生效。不要从父进程删除 `COPILOT_HOME`：真正接线与拆线必须用同一个用户配置目录。
- **A4（App）**：T001 的 `input.escalated`（会话内提问）、`input.session_message`（`actor.via=postToolUse`、原文“只要 int”）、`input.resolved` 依次发生；核对同一绑定会话、问题号及答复引用的 `M-…`。槽位还要求同一 worker 的表单投递回执。脚本代选只验证测试任务，不代表真实用户授权。
- **隔离探针**：`python tools/live.py copilot-e2e prepare` 后运行 `python tools/live.py copilot-e2e probe <运行>`，无需接线或调用模型。需要 Node.js 和本机 Copilot 随附的运行时与 SDK（可用 `TSW_LIVE_COPILOT_RUNTIME` 指定 `copilot-runtime.exe`）。探针在运行目录内使用独立数据目录、账本和 `COPILOT_HOME`，不污染 A4；`run --yes` 在接线前自动运行。`probe.json` 只对本次运行的构建有效，`rebuild` 后重跑，缺少证据不能通过 `verify`。
  - **P1（CP008、CP016）**：向分支构建生成的 PowerShell `preToolUse` 注入模拟请求，核对 CC-B13 拒绝代答、CC-B14 拒绝 worker 内置建 PR、CC-B15 拒绝主会话原生表单且允许 worker 表单。不会实际执行被拒动作。主会话通过真实 MCP 调用 `present_question`，核对立即返回原选项、不产生待答请求。
  - **P2（CP029）**：真实 `stage_file` 同步 worker 平铺文件、主会话两个任务及同任务 `work` / `runs` 的同名文档和相对图片，全部写完再比对路径、双链接与内容。不代替 App 或门户点击观察。
  - **P3（CP030）**：在隔离 worker 已用 `tsw-ask_user` 落账时，对主会话执行 `/mcp reload` 对应的 `session.mcp.reload`，核对主会话身份与构建不变、`whoami.runtime.started_at` 更新，同时 worker 的会话、任务与 MCP 启动时间不变。向隔离 `postToolUse` 注入表单结果，worker 用返回的消息号登记答复，P1 复核账本中只有 worker 的问题且引用正确。这不是 A4 的真实 App 表单证据。验证运行时而非输入框，不要求已有会话重载 hooks。
