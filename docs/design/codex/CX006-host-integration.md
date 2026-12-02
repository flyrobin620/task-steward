# CX006 Codex 宿主集成：插件、render、hooks、worker 承载与派发

- 状态：**已搁置**（2026-12-02，T371，[决定 0005](../../decisions/0005-shelve-codex-host.md)）。实现已从 main 撤回，保存在两个仓库的标签 `archive/codex-host-t371` 中；以后继续时，先读 §14。原状态：用户已确认（2026-11-30，T371，M-T371-1），S2 与 S3 已实现并合并（PR #111、#114），后撤回。本文以下各节描述的是标签中的实现，不是 main 上的行为
- 日期：2026-11-30
- 实现：[DN006 插件层](../DN006-plugin-layer.md)
- 相关：[CX001 Codex 上的会话与角色](CX001-sessions-and-hosts.md) · [CX004 Codex 评审器](CX004-reviewer.md) · Claude Code 的对应文档 [CC006](../claude-code/CC006-plugins.md)、[CC008](../claude-code/CC008-guardrails.md)

## 1. 范围

本文是 DN006 插件层在 Codex 上的实现：宿主集成 `codex`（插件、render 生成的说明、hooks 与护栏）与会话适配器 `codex-app-server` 承载 worker（创建、投递、找回、标题、分组、归档），以及派发、配置校验与能力声明怎样接入。宿主能力对照、角色组合与按调用 `_meta` 的身份解析见 CX001，本文不重复。

目标：在一个以 Codex 为主宿主的数据目录中，主会话是用户在 Codex 桌面 app 中打开的线程，worker 是 tsw 建的 Codex 线程；两者都经 tsw MCP 工作，经 tsw hooks 受护栏约束，在 Codex app 与 workdeck 中可见可写（workdeck 部分见其 DN016）。

不在本文范围（记为 follow-up）：

- Codex 上的例行会话（heartbeat 自动化，CX001 §3）：以 Codex 为主宿主的数据目录先关闭例行会话（`routine.enabled: false`），由主会话每轮 `sync` 与 `attention` 代替；
- `codex-app`（delegated，桌面 app 的 `create_thread`，CX001 §4.1）；
- Claude 主会话 + Codex worker、Codex 主会话 + Claude worker 的混合组合：配置校验拒绝（§6）。

证据标记沿用 CX001：**[实测]**、**[静态]**、**[推断]**；**[实测 Mn]** 为 §9 的实测（T371，codex-cli 0.163.0，证据在执行目录 `evidence/`）。

**不变**：现有 Claude Code 路径。新增行为只在 `plugins.host_integration` 为 `codex`、worker 的会话适配器为 `codex-app-server`、或进程带 `TSW_HOST=codex` 时生效；Claude 的 render 产物逐字节不变，有测试锁定。

## 2. 选用：一个数据目录一个主宿主

- `plugins.host_integration` 仍是单值，取 `claude-code` 或 `codex`（新增）。`codex` 时 `roles.orchestrator.session` 与 `roles.worker.session` 为 `codex-app-server`；评审器任选（推荐 `copilot-cli` 的 `grok-4.7`，CX001 §3）。
- 一个数据目录只为一个主宿主 render：Codex 的说明（`AGENTS.md`、`.agents/skills`）与 Claude 的（`CLAUDE.md`、`.claude/skills`）不同时生成，避免两套主会话同时以为自己该编排。切换主宿主是改配置后 `tsw host render`；旧宿主的生成文件由 render 删除（只删 render 自己写过的文件，按清单）。
- **试用与验收用单独的数据目录**：用户现有的数据目录继续由 Claude 主会话编排；Codex 的验收（T371 验收第 5 条）在新建的数据目录中进行（`tsw init`，`host_integration: codex`），任务指向一个试用仓库。两个数据目录的账本、租约互不相干；tsw MCP 按会话目录认领数据目录（`tsw-home.json` 的 `claim_sessions`），同一份插件同时服务两者。

## 3. 插件与 render

### 3.1 Codex 插件

Codex 插件从本地 marketplace 安装（`codex plugin marketplace add <目录>`、`codex plugin add <插件>@<marketplace>`），安装时复制进 Codex 的插件缓存 [实测 M1]。实测：hooks 命令中的 `${PLUGIN_ROOT}` 与 `${CLAUDE_PLUGIN_ROOT}` 在加载时展开为缓存中的插件目录，**MCP 条目的参数不展开任何变量、也不按插件目录解析相对路径**（Codex 自带插件的 `.mcp.json` 同样写绝对路径）；MCP 条目的 `env` 生效 [实测 M1]。所以 Codex 插件由 `tsw host render` **生成**，写绝对路径：

| 数据目录中的生成文件 | 内容 |
| --- | --- |
| `codex/marketplace/.agents/plugins/marketplace.json` | 本地 marketplace `task-steward-local`，列出插件 `task-steward` |
| `codex/marketplace/plugins/task-steward/.codex-plugin/plugin.json` | `mcpServers: ./.mcp.json`、`hooks: ./hooks/hooks.json`，版本为产品版本 |
| `…/task-steward/.mcp.json` | `tsw` 服务器：运行 render 的 Python 的绝对路径 + 产品检出中 `plugin/bin/tsw_launch.py` 的绝对路径 + `mcp`；环境 `TSW_HOST=codex`、`TSW_REPO=<检出>`；**不带 `--home`**：MCP 进程的目录就是线程目录 [实测 T369]，`tsw` 按目录认领数据目录；不在任何数据目录中的线程得到 `~/.tsw` 或 `TSW_HOME`，在那里是未知会话，只开放 `whoami`（CX001 §5） |
| `…/task-steward/hooks/hooks.json` | §4 的 hooks，同样写绝对路径 |

路径含空格时 render 拒绝并说明（§4.1：hook 命令经 PowerShell 运行，不能加引号）。产品更新后 `tsw host render` 重写这些文件，`update_plugin` 运行 `codex plugin add` 让缓存跟上；hook 命令不变时 Codex 不要求重新信任（信任按命令的哈希记录 [静态：`hooks/list` 的 `currentHash`]）。

插件 MCP（或用户配置中的 MCP）对用户所有 Codex 线程生效：这正是线程在 Codex app、`codex exec resume`、workdeck 中续用时都有 tsw 工具的前提（T369 实测：按线程注册的 MCP 在别的客户端续用时不带上）。

### 3.2 render 生成的说明

`tsw host render` 在 `host_integration: codex` 时生成：

| 数据目录中的文件 | 来源 | 对应 Claude 的 |
| --- | --- | --- |
| `AGENTS.md` | 与 `CLAUDE.md` 同一份来源，宿主块取 Codex 的 | `CLAUDE.md` |
| `.agents/skills/orchestrate/SKILL.md` | `tsw/host/orchestrate_skill.md` | `.claude/skills/orchestrate/SKILL.md` |
| `.agents/skills/handle-input`、`task-intake`、`gh-account`、`tsw-update` | 同名来源 | 同名 skill |
| `roles/worker.md` | `plugin/roles/worker.md`（两个宿主同一份） | 同 |

**单一来源加宿主块**：skill 与说明中只有少数步骤依赖宿主（建会话、发消息、结束一轮的提问框、定时）。来源文件里这些段落写成宿主块：

```text
<!-- host: claude-code -->
……Claude 的做法（start_session、send_message、wrap_up）……
<!-- host: codex -->
……Codex 的做法（session_launch、session_send、直接在回复中提问）……
<!-- /host -->
```

render 只保留当前宿主的块，其余原样输出。没有宿主块的文件两个宿主相同。Claude 的产物与本改动之前逐字节相同（单元测试比较），这样已有数据目录 render 后无变化。

worker 说明 `roles/worker.md` 也按宿主块写，但它是会话 prompt 的开头、要在建会话时整体传入：render 把它展开成每个宿主一份（`roles/worker.md` 为当前主宿主的版本），`attempt_start` 的副本一致性检查（DN006 §6.2）比较展开后的内容。改 worker 说明前按任务书先告诉主会话。

Codex 中没有的 Claude 能力在说明中的替代：

| Claude | Codex |
| --- | --- |
| `start_session` + `attempt_reconcile` | `session_launch`（§5.1） |
| `send_message`（唤醒、投递、认领） | `session_send`（§5.4） |
| `wrap_up` 的提问框与 `blocked` | 直接在回复中写问题与选项；Codex 没有等待用户的标记，账本中的待答问题即状态 |
| `update_plan` 任务列表 | 不用 |
| `CronCreate`（例行会话） | 不用（§1） |

### 3.3 能力缺失时的提示

- `whoami` 增加 `host`（`claude-code` / `codex`）与 `hooks`（`active`：本会话的 hooks 运行过；`unseen`：没有运行记录）。hooks 运行时 SessionStart 记一个缓存标记（数据目录 `cache/hooks-seen/<会话>`，可重建，不是账本事实）。
- `unseen` 时主会话 skill 要求在一轮开头提醒用户信任 tsw 插件的 hooks（§4.3），并把规则强度视为 advisory。

## 4. hooks 与护栏

### 4.1 事件

Codex 接受 Claude 格式的 `hooks.json`，输入与输出也与 Claude 相同 [实测 M2]。生成的 `hooks/hooks.json` 注册与 Claude 相同的五个事件，命令为 `<python> -X utf8 <检出>/plugin/bin/tsw_launch.py guard <事件> --host codex`（不加引号：Codex 在 Windows 上经 PowerShell 运行 hook 命令，带引号的路径后接参数在 PowerShell 中是语法错误，实测带引号的写法一个 hook 都没有运行 [实测 M2]）：

| 事件 | 用途（同 CC001 §6、CC008） | Codex 上的差异 |
| --- | --- | --- |
| SessionStart | 注入本会话的角色、任务、可写路径；记 hooks 运行标记 | 与 Claude 相同：`hookSpecificOutput.additionalContext` 进入模型上下文 [实测 M2] |
| UserPromptSubmit | 记录用户消息（`M-…`），识别 tsw 投递的消息（§5.4） | 同上；输入带 `prompt`、`turn_id` [实测 M2] |
| PreToolUse | 写入范围、危险命令、block list | shell 工具名就是 `Bash`、`tool_input.command` 为命令文本；编辑工具为 `apply_patch`，`tool_input.command` 为整个补丁，路径从补丁头解析；`permissionDecision: deny` 时不执行、理由回到模型 [实测 M2] |
| PostToolUse | 与 Claude 相同的少量用途 | — |
| Stop | 结束前检查（问题未登记、提交未完成等） | `decision: block` 让模型再答一次，第二次的输入带 `stop_hook_active: true` [实测 M2] |

### 4.2 身份

`tsw guard --host codex` 从 hook 输入的 `session_id` 取会话：它就是线程 ID（`codex exec --json` 的 `thread.started`），与 MCP `_meta.threadId` 相同 [实测 M2、T369]。hook 进程继承 Codex 进程的环境 [实测 M2]：从 Claude 会话里启动的 Codex 会带着 `CLAUDE_CODE_HOST_SESSION_ID`，所以 `--host codex` 时**忽略**该变量。Claude 路径（没有 `--host`）不变。

### 4.3 信任与规则强度

- Codex 不运行未被信任的 hooks [实测 T369]。安装（§8）的最后一步提示用户在 Codex 中信任 tsw 插件的 hooks 一次；tsw 不替用户信任，也不在任何正式路径中用 `--dangerously-bypass-hook-trust`。
- 规则强度：M2 证明了 hooks 被信任后能确定性地拦截 `Bash` 与 `apply_patch`，`codex` 宿主集成声明 `enforced`（DN006 §6.3），前提是 hooks 已被信任：会话的 `whoami.hooks` 为 `unseen` 时按 advisory 对待（下一条）。hook 出错、超时时 Codex **放行**：PreToolUse 的 hook 抛出异常（退出码 1）、以退出码 2 结束（Claude 中这表示拒绝），或超过配置的 `timeout`（4 秒对 25 秒），工具都照常执行；只有 JSON 的 `permissionDecision: deny` 拦截 [实测 M2b，证据 `evidence/M2b-hook-failures.json`]。tsw guard 只用 JSON 拒绝，自身出错时也放行并在 stderr 报告，与 Claude 上的做法相同（CC008），所以 `enforced` 的含义与 Claude 一致：护栏是确定性的拦截，但 guard 自身故障时不兜底。
- `whoami.hooks` 为 `unseen` 的会话按 advisory 对待，与宿主声明无关。

### 4.4 block list 与沙箱

- worker 线程按用户的决定使用 `danger-full-access`（F-T369-3 驳回：本机 Windows 的 `workspace-write` 沙箱跑不了 shell 命令，CX001 §9 G1）。所以写入范围与危险命令只靠 tsw hooks 与 tsw 工具自己的检查（`mcp-gate`），没有宿主沙箱兜底。护栏：
  1. CC008 的 block list（CC-B*）按 Codex 的工具映射：`apply_patch` 的 `*** Add File:`、`*** Update File:`、`*** Delete File:`、`*** Move to:` 路径都必须在可写路径内且不在账本等受保护目录；shell 命令按与 Claude `Bash` 相同的解析（受保护目录的写入、`git push` 授权、合并命令形状、`gh auth switch` 等）；
  2. `approval_policy: never`：worker 不会弹出批准框等用户；
  3. hooks 不生效（`unseen`）时，主会话在 G-ACCEPT 中核对 `git status` 与 diff 范围（同 advisory），报告写明；
  4. 主会话线程不使用 `danger-full-access`：它在用户的 Codex app 中运行，权限由用户在 app 中选择（推荐 `workspace-write` 加按需批准；本机沙箱失败时 app 会请求批准）。
- 合并命令的放行（Claude 的 auto 模式规则，CC008 §6）在 Codex 上不需要：`danger-full-access` + `never` 不询问；把关全部在 PreToolUse 的 block list 中，规则与 Claude 相同。

## 5. worker 承载与派发（`codex-app-server`）

### 5.1 创建：`session_launch`

主会话（Codex 线程）没有建线程的宿主工具，tsw 直接建（DN006 §4 的 direct）。新增主会话工具 `session_launch(task_id, attempt, generation)`，用在 `attempt_start` 之后，代替 Claude 的 `start_session` + `attempt_reconcile`：

1. 校验：attempt 处于 `starting`、代次有效、worker 适配器为 direct 且 `interactive`。
2. 读恢复文件 `cache/codex-launch/<会话名>.json`（可重建的缓存）：已有线程 ID 时跳到第 5 步（重试幂等）。
3. 启动一个短命的 `codex app-server`（stdio，同 CX004 的评审器）：`thread/start`（`cwd` 为 `attempt_start` 准备的目录，`model`、`sandbox: danger-full-access`、`approvalPolicy: never`，不按线程注册 MCP：用插件的），`thread/name/set` 为 `attempt_start` 返回的标题，移入侧栏分组（§7）。
4. **先写恢复文件（线程 ID、会话名、代次），再做任何会让线程运行的事。**
5. 运行第一轮：prompt 为 `attempt_start` 返回的 `prompt`（派发为 worker 说明 + 任务指令，预启动为待命说明），经 §5.2 的承载方式启动。这一次投递有固定的投递 ID 与输出文件，先记进恢复文件再启动；承载脚本运行 Codex 之前以独占创建的方式认领这次投递（输出旁的 `.claim`），认领不到的承载脚本什么都不运行，所以同一次投递 Codex 至多运行一次。prompt 在启动任何承载脚本之前完整写入投递旁的 `.prompt`（先写临时文件再改名），承载脚本把这个文件作为 Codex 的输入，不经父进程的管道：父进程中途退出也不会让 Codex 收到截断的 prompt；重试沿用同一个文件。
6. 第一轮被 Codex 接受（§5.2 的判据）后，记账：派发为 `attempt.bound`（T08，`brief_delivered` 的回执为承载进程的启动记录），预启动为 `attempt.prestarted`。会话 ID 为线程 ID。
7. 返回线程 ID、标题，以及给用户的打开方式（Codex app 需要重启才看到，§7.3）。

结果未知时（工具超时、主会话中断）主会话重新调用同一 `session_launch`：第 2 步的恢复文件让它续上而不是再建线程；记下的投递还没有被认领时，重试为同一次投递再启动承载脚本（不新建投递），由认领到的那一个运行 Codex；等待之后仍没有证据时返回 `unknown`（保留恢复文件，不记 `not_created`）。恢复文件也丢失时按 §5.3 对账。

### 5.2 承载：每一轮一个 Codex 自己的进程（G3）

原型在 tsw 自己启动的 app-server 中跑一轮，进程结束就中断这一轮（CX001 §9 G3）。正式实现：

- **每一轮由 `codex exec resume <线程 ID> -` 运行**，prompt 从标准输入传入，`-c` 给出模型、推理强度、`sandbox_mode`、`approval_policy`。tsw 以分离方式启动它（Windows 上 `DETACHED_PROCESS`、新进程组，不继承 tsw 的控制台与管道），**它是 Codex 自己的进程，一直运行到这一轮结束**，与启动它的 tsw MCP 进程、主会话线程的生命周期无关。（**这一条后来被实测推翻**：从 MCP 工具中启动时，它脱离不了调用方 Codex 的 job，会被一起结束，见 §14.1。下一条的 M3 是从 Codex 之外启动的。）workdeck POC 用同一条路径给线程发消息并跑通 [实测 T369]。
- 线程被 Codex app 持有时（用户在 app 中打开了它），`exec resume` 被拒（“already has an active writer”）[实测 T369]：改用 `codex queue --thread <线程 ID> --message <文本>`，由 app 作为下一轮运行 [实测 T369]。规则与 workdeck 一致：先直接续用，遇 active writer 改经队列。
- 实测：分离启动的 `codex exec resume <ID> --json -c sandbox_mode="danger-full-access" -c approval_policy="never" -` 在启动它的进程退出后跑完整的一轮（shell 命令与 `apply_patch` 都成功），线程记录的 `sandbox_policy` 为 `disabled`、`approval_mode` 为 `never` [实测 M3]。
- “被接受”的判据：`--json` 输出在限时内出现 `turn.started`（在 `thread.started` 之后）[实测 M3]；或 `codex queue` 成功返回。进程的输出写到 `cache/codex-turns/<线程>/<时间>.jsonl` 供排查（缓存，可删），退出码与结束时间写到同目录的 `.done`。
- 不用 Codex 的共享守护进程 `codex app-server daemon`：桌面 app 运行时它的控制 socket 不存在（`daemon version` 连接失败），app 不经它运行 [实测 M4]，所以它既不能让 app 看到新线程（G6），也只是多一个要管理的常驻进程。
- 不用 tsw 的常驻服务（Dashboard 服务）持有 app-server：它重启或更新时会中断所有 worker 的一轮，且把 worker 的生命周期绑在一个与 Codex 无关的进程上。

### 5.3 找回与第一轮之前的线程（G5）

- 线程在第一轮之前 `thread/list` 列不出来，但已经在线程库 `state_5.sqlite` 的 `threads` 中（带名称，`first_user_message` 与 `preview` 为空）[实测 M3]。它**什么都做不了**：没有任何一轮就没有工具调用与写入。workdeck 不列出 `first_user_message` 为空的线程（DN016）；桌面 app 是否在重启后列出它未实测 [推断：app 也用 `thread/list`，不列出]。
- §5.1 的顺序保证：凡是运行过的线程，其 ID 都先写进了恢复文件。所以结果未知时：
  1. 恢复文件在：按其中的线程 ID 续上；
  2. 恢复文件不在：`thread/list`（`cwd` = attempt 目录）找本目录的线程，第一条用户消息带本代次的关联标记（prompt 首行 `tsw-session: <会话名>`）的就是它，补记绑定；
  3. 都找不到：线程没有运行过（或不存在），以 `not_created` 收口（DN002 T09，代次作废，下一次用新代次）。可能留下的未运行线程不可见、不运行，无需清理。
- 第一轮在限时内没有开始时：没有承载脚本认领这次投递的，tsw 把认领标为作废（`void`），之后到达的承载脚本不运行 Codex，以 `not_created` 收口；已被认领（Codex 已在运行）的，结果为 `unknown`，不收口、不再投递。重试时启动替代的承载脚本失败（找不到 `codex`、启动出错）同样先尝试作废认领：只有 tsw 自己作废成功才以 `not_created` 收口，已被认领时为 `unknown`。
- 能力声明因此满足 DN006 §4.1 的关联标记条件（`correlation_tag`）：`codex-app-server` 的 `interactive` 改为 `true`，DN006 §4.1 与 §13 B7 相应更新。

### 5.4 消息：`session_send`

Codex 线程之间没有跨会话消息。新增工具 `session_send(to, message)`，tsw 经 §5.2 的方式（续用或队列）给另一个 tsw 会话投递一轮：

| 调用者 | 允许的收件人 | 用途 |
| --- | --- | --- |
| worker | `whoami.orchestrator_session`（当前持租主会话） | 唤醒（`wake`） |
| 主会话 | 本数据目录登记的 worker 与备用会话 | 派发待命会话、任务书更新、转达答复 |

- 工具结果的 `wake` 在 Codex 宿主上指向 `session_send`（Claude 仍为 `send_message`）。
- **投递的消息不是用户的话**：tsw 在消息首行加 `<tsw-session-message id="…" from="…">`，并在 `cache/session-messages/<id>` 记下正文摘要。UserPromptSubmit hook 看到首行标记且摘要相符时，按“其他会话的消息”处理（不登记为用户消息，DN006 §8.11）；没有记录或不符时仍当作用户的话（用户自己输入同样文字不会被误当作系统消息而丢失）。
- 不做自动重发：投递结果未知时返回 `unknown`，由调用者对账（同 workdeck 的规则）。

### 5.5 停止、标题与归档

- tsw 能直接改 Codex 线程的标题与归档（`thread/name/set`、`thread/archive`）。DN002 §5.8 的标题与归档仍由账本驱动：`attention.sessions` 中 `codex-app-server` 会话的条目，主会话调用新工具 `session_apply(task_id, attempt, action)`，由 tsw 执行并记 `session_record`（Claude 会话仍由主会话用宿主工具执行、再 `session_record`）。
- “只改 tsw 给的标题”（DN002 §5.8）不变：先 `thread/read` 读当前标题，与 tsw 记下的不同时视为用户改过，不动。
- 停止运行中的一轮：`turn/interrupt` 需要持有线程的进程；tsw 只在自己启动的承载进程上做（结束该进程），app 持有时不能停，结果写明。

## 6. 能力声明与配置校验

| 项 | 改动 |
| --- | --- |
| `HOST_INTEGRATIONS` | 加 `codex`；`capabilities` 的规则强度见 §4.3 |
| `SESSIONS["codex-app-server"]` | `interactive=True`、`prestart=True`（先建线程以待命说明跑一轮，派发时 `session_send` 投递任务书）、`wake="push"`（`session_send`）、`dispatch_window=False`、`user_direct_chat=True`、`timer=False`、`detach=False` |
| `PERMISSION_NAMES["codex"]` | `ask` → `read-only` + `on-request`；`edits` → `workspace-write` + `never`；`auto`、`full` → `danger-full-access` + `never`（§4.4）。worker 默认 `auto` |
| 配置校验（DN003 §4） | `host_integration: codex` 时：`roles.orchestrator.session` 与 `roles.worker.session` 须为 `codex-app-server`；`routine.enabled` 须为 `false`（§1）；评审器与 worker 同为 GPT 时沿用“同一模型”警告。`host_integration: claude-code` 时 worker 不能用 `codex-app-server`（混合组合，§1） |
| 账本与契约 | 不新增事件类型：绑定、预启动、标题与归档沿用现有事件；新增三个 MCP 工具（`session_launch`、`session_send`、`session_apply`）与 `whoami` 的两个字段，都是只增（compatibility.md） |
| Dashboard | Codex 会话的链接显示线程 ID 与 `codex resume <ID>`（没有桌面 app 的深链接，CX001 §7）；改 Dashboard 前按任务书先告诉主会话 |

## 7. 侧栏分组与标题

### 7.1 分组

- 每个数据目录一个线程分组“TaskSteward · <数据目录名>”：第一次 `session_launch` 时 `threadSection/create`，分组 ID 记在 `cache/codex-section.json`，之后先按 ID 核对（分组被用户删掉时重建）。
- worker 线程建好后 `thread/section/move` 移入。主会话线程不移动、不置顶：它是用户自己建的线程，协议也没有置顶的方法（线程库有 `is_pinned` 列与名为 “Pinned” 的分组，但没有对应的请求 [实测 M4]）。

### 7.2 标题

沿用 DN002 §5.8：`[待命] <基准>`、`<基准>`、`[已验收] <基准>`、`[已取消] <基准>`，基准含任务 ID。Codex 线程标题就是线程名，找回不依赖标题（§5.3 用恢复文件与关联标记），所以标题不必带会话名。

### 7.3 桌面 app 运行中看不到新线程（G6）

T369 用户实测：Codex app 运行中看不到其他进程新建的线程，重启 app 后才出现。本设计不能消除它（除非 M4 证明守护进程路线可见），处理为：

- `session_launch` 的结果与主会话的派发汇报写明“Codex app 需要重启才看到新 worker”；workdeck 读 Codex 的线程库，立即可见（DN016）；
- 用户在 app 中打开 worker 之后，tsw 与 workdeck 的投递自动改经队列（§5.2）；
- 标题、分组的改动在运行中的 app 中是否可见，留到 S3 的用户验收时看（需要用户在 app 中确认），结果写回本节。

## 8. 安装（`tsw setup`）

`host_integration: codex` 的数据目录由 `tsw setup` 处理 Codex 的安装，每一步在用户确认的安装流程中进行（DN009）。宿主问题可选 `codex`（默认仍是 `claude-code`）；选 `codex` 时不问 Claude Code 的用户设置，新数据目录的初始配置为主会话与 worker 用 `codex-app-server`（Codex 的模型）、`routine.enabled: false`（§2、§6）。步骤是 `machine`、`shim`、`path`、`home`、`render`、`codex`、`dashboard`、`workdeck`：没有 Claude Code 的插件与用户设置两步。`tsw setup` 不迁移宿主：复用的已有数据目录配置的 `plugins.host_integration` 与所选宿主不同时，`check` 与 `plan` 在任何改动之前报告前提不满足，并说明换宿主的做法（用配置工具改 `plugins.host_integration` 与 §2 的角色，`tsw host render`，再重跑 setup）或改用新的数据目录；`verify` 也核对配置的宿主等于安装的宿主。

1. **前提**（`check`、`plan`）：PATH 中有 `codex`，`codex login status` 成功（宿主问题回答之前不查任何宿主的命令行，只有 Codex 的机器不会在提问前被 Claude Code 缺失拦下；`setup.ps1` 同样不再因为找不到 `claude` 而退出）；宿主为 `codex` 时人类渠道不能选 `teams-chat`（它经例行会话收回答复），答案与配置校验都拒绝；登录命令的输出不转出（它可能显示 API key 的一部分）。不满足时前提不满足，不安装。
2. **render**：Codex 的 render（§3），插件中的解释器与检出是运行 `tsw setup` 的那两个；生成的文件与当前要的不同或检出变了时重新 render。
3. **登记市场并安装插件**（`codex` 步骤，§3.1，[实测 M1]）：先把归属（`marketplace_before`、`installed_before`）写入 `install.json`。`task-steward-local` 没有登记时 `codex plugin marketplace add <数据目录>/codex/marketplace`；已从同一来源登记时跳过；从别的来源登记时（另一个数据目录）先 `codex plugin marketplace remove task-steward-local` 再登记本数据目录的（Codex 拒绝同名不同来源）。插件没有安装、不来自本数据目录、或缓存中的副本与生成的文件不同时 `codex plugin add task-steward@task-steward-local`（重跑即更新缓存）。
4. **替换 T369 POC 的条目**：`$CODEX_HOME/config.toml`（默认 `~/.codex/config.toml`）中的 `[mcp_servers.tsw]` 与它的子表（`[mcp_servers.tsw.env]` 等）先在同一目录备份为 `config.toml.tsw-backup-<时间>`，再只删除这些表（从表头到它最后一行键值，连同其后的空行），其他内容——注释、顺序、换行符——逐字节不变；Python 3.11 以上另用 `tomllib` 核对删除后的文档就是原文档去掉 `mcp_servers.tsw`，不是时不改。备份路径记入安装记录。以别的写法（点号键、内联表）定义的 `mcp_servers.tsw` 不改，计划中报告为要手工删除；报告只写行号、键路径与写法，不写那一行的值或注释（可能是令牌）。不写 Codex 配置中的任何其他键（市场与插件的表由 Codex 自己的命令写）。
5. **手工步骤**：计划与结果列出“在 Codex app 中信任 tsw 插件的 hooks，然后完全退出并重新打开 Codex app”；tsw 不替用户信任（§4.3）。`next` 说明在 Codex app 中以数据目录为项目新建线程、输入 `$orchestrate` 开始主会话。
6. **核对**（`verify`）：`codex plugin marketplace list --json` 中 `task-steward-local` 的来源是本数据目录；`codex plugin list --json` 中插件已安装、启用、来自本数据目录，缓存副本与生成的文件相同；`config.toml` 中没有 `mcp_servers.tsw`；在数据目录启动的 app-server 的 `mcpServerStatus/list` 中 `tsw` 只由插件提供；`hooks/list` 中插件 hooks 的 `trustStatus` 都是 `trusted` 或 `managed` 时通过，否则在安装阶段为“未核对”并给出信任的说明，在 `--after-reload` 时为失败；app-server 查询失败时这两项在安装阶段为“未核对”并给出原因，在 `--after-reload` 时为失败。
7. **卸载**（`uninstall`）：只移除安装加入的：`installed_before` 为假时 `codex plugin remove task-steward@task-steward-local`，插件仍来自本数据目录时才移除（来自别处时保留并报告）；市场是安装登记的（之前没有，或之前来自别处）且现在仍来自本数据目录时 `codex plugin marketplace remove task-steward-local`；读不到 Codex 的插件或市场列表时什么都不移除、卸载停下；之前从别处登记的来源不恢复，报告出来。失败时卸载停在这一步（垫片与 PATH 不动），修正后重跑。POC 条目不自动恢复，报告备份路径。
8. **更新**：`tsw host render` 之后的 `update_plugin` 在 Codex 已有插件副本、且 `task-steward-local` 登记的是本数据目录时运行 `codex plugin add`，插件于是指向这次 render 的检出与解释器；登记的是别的数据目录时不运行，说明在本数据目录重跑 `tsw setup install`；读不到市场列表或没有登记时也不运行，报告为未核对。`tsw host update` 与 `update-plan` 在 Codex 数据目录中不计划、也不写 Claude Code 的 auto 模式规则；插件副本是否最新按 Codex 缓存中的副本与 render 生成的文件是否相同判断，刷新失败时保持待做，同一提交上再次运行会重新刷新。

命令行的 JSON 形状按 codex-cli 0.163.0 在隔离的 `CODEX_HOME` 中实测（不碰用户的配置）：`plugin marketplace add --json` 给出 `alreadyAdded`，同名不同来源时退出码 1；`plugin list --json` 的 `installed[]` 带 `pluginId`、`enabled`、`source.path`；`login status` 未登录时退出码 1；app-server 的 `HookTrustStatus` 取 `managed`、`untrusted`、`trusted`、`modified`。

## 9. 实测清单（实现前，需要用户同意）

以下实测需要在本机用真实 Codex 运行模型（GPT，低推理强度），在执行目录下新建的临时目录中进行。其中 M2 要让未经信任的探针 hooks 运行：在一个只为实测新建的空目录中用 `--dangerously-bypass-hook-trust`，或由用户在 Codex app 中信任探针 hooks；M3 要以 `danger-full-access` 运行线程（用户在 T369 的决定）。**这两项都需要用户在本任务中同意后才运行**（宿主的权限检查拒绝了未经确认的运行）。

结果（2026-11-30，用户同意后运行，证据在执行目录 `evidence/` 与 `probe/`）：M1、M2（含 hook 出错与超时，M2b）、M3 完成，结论写在 §3.1、§4、§5.2、§5.3；M4 完成守护进程与置顶两项，app 中的可见性留到 S3。

| 编号 | 实测 | 决定什么 |
| --- | --- | --- |
| M1 | Codex 插件：插件根目录变量、插件 MCP 条目能否带 `env` 与工具放行、本地目录作为插件来源安装与更新（在隔离的 `CODEX_HOME` 中，不碰用户配置） | §3.1、§8 第 2 步走插件还是用户配置 |
| M2 | hooks：五个事件的输入字段（`session_id` 是否等于 `_meta.threadId`、`tool_name`、`tool_input` 形状）；PreToolUse 对 `apply_patch` 与 shell 返回拒绝时不执行、理由回到模型；SessionStart / UserPromptSubmit 的注入格式；Stop 阻止一次；hook 出错与超时时 Codex 怎样处理 | §4 的实现；规则强度能否升为 `enforced` |
| M3 | 承载：未运行的线程不在线程库中、不出现在 app；分离启动的 `codex exec resume` 在启动它的进程退出后跑完一轮；`--json` 中表示“已接受”的事件；`-c sandbox_mode` / `approval_policy` 生效 | §5.2、§5.3 |
| M4 | 守护进程：`codex app-server daemon` 在 Windows 上能否启动、桌面 app 是否连它；置顶与分组的协议方法；app 运行中标题与分组改动是否可见（后两项需要用户看 app） | §5.2 备选、§7 |

## 10. 测试层级

| 层级 | 覆盖 |
| --- | --- |
| unit | 宿主块的 render（Claude 产物逐字节不变、Codex 产物）；`apply_patch` 补丁头与 shell 命令的路径解析；能力声明与配置校验；权限映射 |
| component | `session_launch` 的顺序与恢复（替身 app-server 与替身 `codex` 命令：恢复文件在 / 不在、线程运行过 / 没有、active writer 改队列、不接受时 `not_created`）；`session_send` 的标记与 UserPromptSubmit 识别 |
| surface | 真实 stdio MCP 进程（`TSW_HOST=codex`）调用三个新工具；`tsw guard` 以 Codex 的 hook 输入运行（录制自 M2 的样本） |
| conformance | 替身 app-server 的请求形状（录制自实测）；`codex-app-server` 的 interactive 适配器满足 DN006 的会话适配器一致性测试（幂等、结果未知对账、错误码） |
| live | `codex-worker` 扩展为 `codex-dispatch`：隔离数据目录中由脚本扮演主会话调用 `attempt_start` → `session_launch`，worker 线程调用 `whoami`、`progress_note`、`session_send` 唤醒主会话；`codex-hooks`：M2 的样本场景（需要 §9 的同意）。都在本机，运行目录在数据目录之外 |

## 11. 阶段

| 阶段 | 内容 | 交付 |
| --- | --- | --- |
| S0 | 本文与 CX001、DN006 的修订；workdeck 的 DN016 | 设计 PR，用户确认后合并 |
| S1 | §9 的实测 M1–M4（需用户同意），结果回写本文 | 并入 S2 的 PR |
| S2 | 插件与 render（§3）、hooks 与 guard（§4）、`session_launch` / `session_send` / `session_apply`、能力与配置校验（§5–§7）、Dashboard 的会话链接、测试与 live | 实现 PR |
| S3 | `tsw setup` 的 Codex 安装（§8），删除 POC 的用户配置条目（用户确认）；单独数据目录中的验收：用户在 Codex app 与 workdeck（含手机）看到主会话与 worker、worker 挂在主会话下 | 实现 PR 与用户实测 |

S2、S3 可以合并为一个 PR；workdeck 的阶段见 DN016，W1（列表、树、对话、`parent` 以 tsw 为准）可与 S2 并行，S3 的验收需要 workdeck 的 W2（消息）已合并。

## 12. 风险

| 风险 | 处理 |
| --- | --- |
| worker 用 `danger-full-access`，hooks 不生效时没有宿主层兜底 | §4.4：hooks 状态在 `whoami` 中可见；`unseen` 时按 advisory 核对写入范围；验收用单独的数据目录与试用仓库 |
| Codex 的协议与命令行变化（实验性的 app-server） | 替身录制自实测；live 场景在每次升级 Codex 后运行；实测版本写进本文 |
| G6 让用户以为 worker 没有建成 | 结果与汇报写明需要重启；workdeck 立即可见 |
| 用户级 MCP 让所有 Codex 线程都启动 tsw | 与 T369 POC 相同：未知会话只开放 `whoami`，不写任何东西 |

## 13. 实现记录（T371，S2、S3）

实现按本文进行，下面是实现中确定的细节与和正文不同之处：

| 位置 | 实现 | 理由 |
| --- | --- | --- |
| §3.2 worker 说明 | 数据目录只有一份 `roles/worker.md`，为配置的主宿主展开；`attempt_start` 的一致性检查比较副本与来源按该宿主展开的内容 | 一个数据目录只有一个主宿主（§2），不需要每个宿主一份 |
| §3.2 skill | Codex 得到 `orchestrate`、`handle-input`、`task-intake`、`gh-account`、`tsw-update`、`tsw-demo`；`teams-chat` 不生成 | Teams 渠道经例行会话收回答复，Codex 上的例行会话尚未实现（§1） |
| §2 切换主宿主 | render 把自己写的文件记在 `tsw-home.json` 的 `host_files`，切换后的 render 只删除另一宿主记下的文件；`.claude/settings.json`（与用户的规则合在一起）与 `roles/worker.md` 不删 | 本改动之前 render 的数据目录没有记录，切换时不删任何旧文件 |
| §3.1 `update_plugin` | Codex 的插件缓存中已有 `task-steward-local` 的副本时才运行 `codex plugin add task-steward@task-steward-local`；没有时只报告，安装由 `tsw setup` 的 `codex` 步骤完成（§8）；S3 起另核对市场登记的来源（§8 第 8 条） | 安装插件要登记市场，属于用户确认的安装流程 |
| §3.1 marketplace 与插件清单 | 字段按 Codex 插件格式写出（`marketplace.json` 的 `plugins[].source` 为本地路径，插件 `.mcp.json` 带 `default_tools_approval_mode: approve`）；格式没有在本机实测之外再核对 | S3 的安装与用户验收核对 |
| §4.1 Stop | Codex 数据目录的主会话 Stop hook 不提醒补充备用会话与例行会话，也不提示“由 workdeck 消息开始的一轮不能建会话”；预启动的提醒指向 `session_launch` | Codex 没有派发窗口（§6），不需要备用会话池 |
| §5.1 第 3 步 | 侧栏分组按 `cache/codex-section.json` 中的 ID 先用 `threadSection/list` 核对，列不出时重建；移动失败（分组已删）时重建一次 | 协议的分组列表方法没有实测 |
| §5.2 承载 | `codex exec resume` 由一个分离启动的小脚本（`tsw/host/codex_turn.py`）运行，它等 Codex 结束后写 `.done`；Windows 上分离并脱离作业对象（不允许时只分离） | `.done` 需要在 tsw 进程退出后由别的进程写；脚本不启动任何常驻服务 |
| §5.4 `session_send` | worker 发给主会话的一轮不带 `-c` 覆盖（沿用主会话线程自己的模型与权限）；主会话发给 worker 的一轮带 worker 的模型与权限 | §4.4：主会话线程不使用 `danger-full-access` |
| §5.5 `session_apply` | 先 `session_check`（`thread/read` 的当前标题），再按结果改名或归档并 `session_record`；`action` 与 `session_check` 给出的下一步不同时不动，返回下一步 | 与 Claude 主会话的步骤一致，记账走同一组工具 |
| §6 Dashboard | `codex-app-server` 会话在 Dashboard 显示会话名、线程 ID 与 `codex resume <ID>` 文本，没有链接 | Codex 桌面 app 没有深链接（CX001 §7） |
| §10 live | `codex-dispatch` 的前提是 Codex 中已安装本检出 render 出的插件（S3）；worker 线程经插件得到 tsw MCP；D3 只认投递记录为 accepted、且这一轮的输出有 `turn.started` 与 `turn.completed` 的唤醒 | live 工具不写 `~/.codex` |
| §5.1 第 5 步、§5.3 | 每次第一轮投递有固定的投递 ID 与输出文件，启动前记进恢复文件；承载脚本 `codex_turn.py` 运行 Codex 前独占创建 `<投递>.claim` 认领它，认领不到的不运行 Codex、在 `<投递>.lost` 记下自己并退出。重试：已开始的记为接受；结束而没有开始的不接受（app 持有线程时改经队列，每次投递至多一次，启动队列命令前记下 `queue`）；还没有被认领的为同一次投递再启动承载脚本，绝不新建投递；限时内没有任何承载脚本认领时 tsw 作废认领（`void`）并记 `not_created`；已被认领而没有结果的、队列命令可能已运行的，只按关联标记核对，找不到就返回 `unknown`（保留恢复文件、不记 `not_created`）；`codex queue` 超时同样是 `unknown`；prompt 写在投递旁的 `.prompt` 中由承载脚本读入，不经管道；启动替代承载脚本失败时只有 tsw 作废认领成功才记 `not_created`（评审 r1 F1、F4，r2 F8，r3 F10、F11） | 结果未知时重新投递会让 worker 收到两次第一条消息；承载脚本由分离的子进程创建输出文件，父进程中断后不能凭“没有输出文件”断定它没有运行 |
| §5.1 第 1 步、§5.4、§5.5 | `session_launch`、主会话的 `session_send` 与 `session_apply` 在任何 Codex 命令之前核对调用者持有本机有效的调度租约（同其他主会话写工具）；worker 的唤醒不要租约，但只能发给持租主会话（评审 r1 F2） | 没有租约的主会话不能建线程或投递 |
| §5.5 `thread/read` | 只有 app-server 明确说线程不存在（错误信息含 not found 等）才算会话不存在；其他失败报告为查询失败，不记录，之后可以重试（评审 r1 F3） | 真实的错误文字没有实测，从严匹配 |
| CX001 §5 列表 | `TSW_HOST=codex` 时 `tools/list` 一律按目录列出，调用没有 `_meta` 线程时是未知会话，继承来的 `CLAUDE_CODE_HOST_SESSION_ID` 都不用（评审 r1 F5） | 从 Claude 会话中启动的 Codex 会把它传给 tsw |
| §6 Dashboard 发给会话的话 | Dashboard 对 worker 问题的答复在 Codex 数据目录中作为 worker 线程的一轮投递（在它的会话目录、带 worker 的模型与权限，同 `session_launch`）；验收对话框的 follow-up 选择与「新建任务」作为主会话线程的一轮投递（`codex exec resume`，app 持有线程时 `codex queue`），原样保留 Dashboard 的首行标记、不加 `<tsw-session-message>`（是用户的话，DN006 §8.11）；结果未知时为 `unknown`、不自动重发；页面显示线程 ID 与 `codex resume <ID>`；主会话 hook 的提示改为在这一轮用 `attempt_start` → `session_launch` 派发（评审 r9 F15、F16）；`codex queue --message` 带多行文字时，Windows 上的 `codex.cmd`（npm 或转发脚本）改为直接启动它转发的程序，否则 cmd.exe 会在第一个换行处截断；无法解析的批处理文件对多行文字不发送 | Claude 的收件箱管道在 Codex 上不存在 |
| §8 安装（S3） | 按 §8 实现：`tsw/host/codex_install.py`（`config.toml` 的表删除、`codex` 命令行与 app-server 的读取）与 `tsw setup` 的 `codex` 步骤、核对与卸载；宿主问题加入 `codex`；`tsw setup` 的 render 用安装所用的解释器与检出；`update_plugin` 先核对市场登记的来源 | 用户 2026-11-30 决定在本任务中完成 S3（M-T371-3）；卸载只移除安装加入的内容，与 DN009 §10 一致 |
| §3.2 与 PR 评审 | Codex 的 `handle-input` 与 `tsw-demo` skill 中 Claude 专用的工具与命令改为宿主块（`session_send`、`$orchestrate`），Claude 的输出逐字节不变；测试覆盖 Codex render 写出的每个说明文件。Codex worker 第一轮的 prompt 以关联标记行开头、其后是 worker 说明，hook 把这一组合认作主会话写的 prompt，不记为用户的话 | PR #111 的 Copilot 评审 |

## 14. 搁置状态与从这里继续（T371，2026-12-02）

PR #111 与 #114 合并后，在用户的真实 Codex 上运行 live 场景 `codex-dispatch` 与安装验收时，发现了下面的问题。用户决定先撤回、归档（[决定 0005](../../decisions/0005-shelve-codex-host.md)）。继续时从标签 `archive/codex-host-t371` 开始：本仓库与 workdeck 各有一个，workdeck 的 Codex 提供器在其 DN016。

### 14.1 MCP 中启动的一轮会被调用方 Codex 一起结束（未解决）

- 现象：live `codex-dispatch` 的 D3 中，worker 用 `session_send` 唤醒主会话，投递已被接受，主会话的一轮也开始了（`turn.started`），但几秒后停住，此后再无输出，也没有写 `.done`。同一时刻 worker 的那一轮结束了。
- 原因（实测，codex-cli 0.172.0，Windows）：Codex 把 MCP 服务器放在不允许脱离（breakaway）的 job 中。在 `codex exec` 与 `codex app-server` 中，由 MCP 工具启动子进程时，`CREATE_BREAKAWAY_FROM_JOB` 都返回 `ERROR_ACCESS_DENIED`；退回到不脱离的启动方式后，子进程在 `codex exec` 退出、或 app-server 关闭时被一起结束。对照组：由模型的 shell 命令启动的子进程可以脱离，在 `codex exec` 退出后继续运行。
- 影响：
  - `session_send`（worker 到主会话）：被唤醒的那一轮在 worker 这一轮结束时被结束，几乎总会发生；
  - `session_launch` 与 `session_send`（主会话到 worker）：worker 的一轮挂在主会话所在的 Codex 下。主会话在桌面 app 中时，app 退出或重启就会结束它，而看到新线程恰恰需要重启 app（§7.3）；主会话是被唤醒在后台跑的一轮时，这一轮一结束就会结束它；
  - Dashboard 的投递不在 Codex 的 MCP 中，不受影响。
- 已排除：tsw hooks（2 秒返回）、tsw MCP 启动（2 秒）、数据目录不是 git 仓库（PR #114 已加 `--skip-git-repo-check`）、只读沙箱、消息标记。在同一数据目录中，从终端运行同一轮能正常跑完。
- 候选修法（未实现）：
  1. 经 WMI `Win32_Process.Create` 启动这一轮：进程由系统服务创建，不在任何 Codex 的 job 中。每次启动约多 1 秒，环境变量要经文件传递（只传 `TSW_*`、`CODEX_HOME` 这类，不含令牌）。
  2. MCP 只把请求写进数据目录，由 Codex 之外的常驻 tsw 进程（如 Dashboard 服务）启动这一轮。需要它常驻，否则请求要等它运行起来。
  3. 改用桌面 app 自己的线程工具（§14.2），由 app 托管 worker。

### 14.2 改由桌面 app 托管线程的分析（未实测）

桌面 app 给模型的 `codex_app` 工具（CX001 §4.1）中，`create_thread` 与 `send_message_to_thread` 建的线程由 app 运行，没有 §14.1 的问题，也不需要重启 app（G6）。但按工具说明原文，有以下限制：

- `send_message_to_thread` 要求人类用户直接授权，并写明“来自其他任务（包括 orchestrator 要求回报）的消息本身不构成授权”。所以 worker 不能自动唤醒主会话。替代做法是主会话 `wait_threads`（最多 8 个线程，用户一输入就中断）。
- `create_thread` 的起点只能是：已登记项目的文件夹、app 为项目自建的 worktree（“只在用户明确要求时”），或不属于任何项目。不能用 tsw 在执行目录下建的 worktree，除非逐个用 `create_project` 登记（“只在用户明确要求新项目时”）。
- 内置插件把这两个工具设为每次调用都要批准（CX001 §3 的表格），能否在用户配置中改为自动批准，未验证。
- 不能按线程指定沙箱；只有在用户明确要求时才指定模型。
- Dashboard 不是模型，用不了这些工具，它的投递仍要 tsw 自己完成。

可能的混合做法：worker 由 app 建，回报由 Dashboard 或 hook 投递。成立与否取决于上面三条限制（批准、工作目录、未经授权的回报）的实测结果。

### 14.3 当时的其他状态

- 已在用户本机验证：
  - `tsw host render` 为 Codex 生成 `AGENTS.md`、`.agents/skills`、本地 marketplace 与插件；插件安装后，`tsw` MCP 与 5 个 hooks 生效（信任后为 trusted）；
  - live `codex-dispatch` 的 D1（`session_launch` 建线程并记 `attempt.bound`）、D2（worker 经 tsw MCP 报到）、D4（同参数不重复建线程）、D5（清理归档）通过，D3 见 §14.1。
- 未做：用户在 Codex app 与 workdeck（含手机）中的验收。
- 已知小问题：
  - 数据目录先按 Claude render、再按 Codex render 时，`.claude/settings.json` 没有被删掉；
  - `tsw setup` 的安装记录每台机器只有一份，所以一台机器上的两个数据目录不能分别对应两个宿主（F-T371-3，搁置）。
- 测试按宿主拆分（F-T371-1）：以后加第二个宿主时，Codex 与 Claude Code 的测试应能分开运行，不应有同时测试两个宿主的用例。
