# CX012 Codex 宿主集成

## 1. 插件与 render

### 1.1 Codex 插件

Codex 插件从本地 marketplace 安装（`codex plugin marketplace add <目录>`、`codex plugin add <插件>@<marketplace>`），安装时复制进 Codex 的插件缓存 [实测 M1]。实测：hooks 命令中的 `${PLUGIN_ROOT}` 与 `${CLAUDE_PLUGIN_ROOT}` 在加载时展开为缓存中的插件目录，**MCP 条目的参数不展开任何变量、也不按插件目录解析相对路径**（Codex 自带插件的 `.mcp.json` 同样写绝对路径）；MCP 条目的 `env` 生效 [实测 M1]。所以 Codex 插件由 `tsw host render` **生成**，写绝对路径：

| 数据目录中的生成文件 | 内容 |
| --- | --- |
| `codex/marketplace/.agents/plugins/marketplace.json` | 本地 marketplace `task-steward-local`，列出插件 `task-steward` |
| `codex/marketplace/plugins/task-steward/.codex-plugin/plugin.json` | `mcpServers: ./.mcp.json`、`hooks: ./hooks/hooks.json`，版本为产品版本 |
| `…/task-steward/.mcp.json` | `tsw` 服务器：运行 render 的 Python 的绝对路径 + 产品检出中 `plugin/bin/tsw_launch.py` 的绝对路径 + `mcp`；环境 `TSW_HOST=codex`、`TSW_REPO=<检出>`；**不带 `--home`**：MCP 进程的目录就是线程目录 [实测 T369]，`tsw` 按目录认领数据目录；不在任何数据目录中的线程得到 `~/.tsw` 或 `TSW_HOME`，在那里是未知会话，只开放 `whoami`（CX011） |
| `…/task-steward/hooks/hooks.json` | §2 的 hooks，同样写绝对路径 |

路径含空格时 render 拒绝并说明（§2.1：hook 命令经 PowerShell 运行，不能加引号）。产品更新后 `tsw host render` 重写这些文件，`update_plugin` 运行 `codex plugin add` 让缓存跟上；hook 命令不变时 Codex 不要求重新信任（信任按命令的哈希记录 [静态：`hooks/list` 的 `currentHash`]）。

插件 MCP（或用户配置中的 MCP）对用户所有 Codex 线程生效：这正是线程在 Codex app、`codex exec resume`、workdeck 中续用时都有 tsw 工具的前提（T369 实测：按线程注册的 MCP 在别的客户端续用时不带上）。

### 1.2 render 生成的说明

`tsw host render` 在 `host_integration: codex` 时生成：

| 数据目录中的文件 | 来源 | 对应 Claude 的 |
| --- | --- | --- |
| `AGENTS.md` | 与 `CLAUDE.md` 同一份来源，宿主块取 Codex 的 | `CLAUDE.md` |
| `.agents/skills/tsw-orchestrate/SKILL.md` | `tsw/host/orchestrate_skill.md` | `.claude/skills/tsw-orchestrate/SKILL.md` |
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

worker 说明 `roles/worker.md` 也按宿主块写，但它是会话 prompt 的开头、要在建会话时整体传入：render 把它展开成每个宿主一份（`roles/worker.md` 为当前主宿主的版本），`attempt_start` 的副本一致性检查（DN012 §2）比较展开后的内容。改 worker 说明前按任务书先告诉主会话。

Codex 中没有的 Claude 能力在说明中的替代：

| Claude | Codex |
| --- | --- |
| `start_session` + `attempt_reconcile` | `session_launch`（CX013 §2.1） |
| `send_message`（唤醒、投递、认领） | `session_send`（CX013 §2.4） |
| `wrap_up` 的提问框与 `blocked` | 直接在回复中写问题与选项；Codex 没有等待用户的标记，账本中的待答问题即状态 |
| `update_plan` 任务列表 | 不用 |
| `CronCreate`（例行会话） | 不用（CX006 §1） |

### 1.3 能力缺失时的提示

- `whoami` 增加 `host`（`claude-code` / `codex`）与 `hooks`（`active`：本会话的 hooks 运行过；`unseen`：没有运行记录）。hooks 运行时 SessionStart 记一个缓存标记（数据目录 `cache/hooks-seen/<会话>`，可重建，不是账本事实）。
- `unseen` 时主会话 skill 要求在一轮开头提醒用户信任 tsw 插件的 hooks（§2.3），并把规则强度视为 advisory。

## 2. hooks 与护栏

### 2.1 事件

Codex 接受 Claude 格式的 `hooks.json`，输入与输出也与 Claude 相同 [实测 M2]。生成的 `hooks/hooks.json` 注册与 Claude 相同的五个事件，命令为 `<python> -X utf8 <检出>/plugin/bin/tsw_launch.py guard <事件> --host codex`（不加引号：Codex 在 Windows 上经 PowerShell 运行 hook 命令，带引号的路径后接参数在 PowerShell 中是语法错误，实测带引号的写法一个 hook 都没有运行 [实测 M2]）：

| 事件 | 用途（同 CC012 §2、CC008） | Codex 上的差异 |
| --- | --- | --- |
| SessionStart | 注入本会话的角色、任务、可写路径；记 hooks 运行标记 | 与 Claude 相同：`hookSpecificOutput.additionalContext` 进入模型上下文 [实测 M2] |
| UserPromptSubmit | 记录用户消息（`M-…`），识别 tsw 投递的消息（CX013 §2.4） | 同上；输入带 `prompt`、`turn_id` [实测 M2] |
| PreToolUse | 写入范围、危险命令、block list | shell 工具名就是 `Bash`、`tool_input.command` 为命令文本；编辑工具为 `apply_patch`，`tool_input.command` 为整个补丁，路径从补丁头解析；`permissionDecision: deny` 时不执行、理由回到模型 [实测 M2] |
| PostToolUse | 与 Claude 相同的少量用途 | — |
| Stop | 结束前检查（问题未登记、提交未完成等） | `decision: block` 让模型再答一次，第二次的输入带 `stop_hook_active: true` [实测 M2] |

### 2.2 身份

`tsw guard --host codex` 从 hook 输入的 `session_id` 取会话：它就是线程 ID（`codex exec --json` 的 `thread.started`），与 MCP `_meta.threadId` 相同 [实测 M2、T369]。hook 进程继承 Codex 进程的环境 [实测 M2]：从 Claude 会话里启动的 Codex 会带着 `CLAUDE_CODE_HOST_SESSION_ID`，所以 `--host codex` 时**忽略**该变量。Claude 路径（没有 `--host`）不变。

### 2.3 信任与规则强度

- Codex 不运行未被信任的 hooks [实测 T369]。安装（CX009）的最后一步提示用户在 Codex 中信任 tsw 插件的 hooks 一次；tsw 不替用户信任，也不在任何正式路径中用 `--dangerously-bypass-hook-trust`。
- 规则强度：M2 证明了 hooks 被信任后能确定性地拦截 `Bash` 与 `apply_patch`，`codex` 宿主集成声明 `enforced`（DN012 §3），前提是 hooks 已被信任：会话的 `whoami.hooks` 为 `unseen` 时按 advisory 对待（下一条）。hook 出错、超时时 Codex **放行**：PreToolUse 的 hook 抛出异常（退出码 1）、以退出码 2 结束（Claude 中这表示拒绝），或超过配置的 `timeout`（4 秒对 25 秒），工具都照常执行；只有 JSON 的 `permissionDecision: deny` 拦截 [实测 M2b，证据 `evidence/M2b-hook-failures.json`]。tsw guard 只用 JSON 拒绝，自身出错时也放行并在 stderr 报告，与 Claude 上的做法相同（CC008），所以 `enforced` 的含义与 Claude 一致：护栏是确定性的拦截，但 guard 自身故障时不兜底。
- `whoami.hooks` 为 `unseen` 的会话按 advisory 对待，与宿主声明无关。

### 2.4 block list 与沙箱

- worker 线程按用户的决定使用 `danger-full-access`（F-T369-3 驳回：本机 Windows 的 `workspace-write` 沙箱跑不了 shell 命令，CX001 §6 G1）。所以写入范围与危险命令只靠 tsw hooks 与 tsw 工具自己的检查（`mcp-gate`），没有宿主沙箱兜底。护栏：
  1. CC008 的 block list（CC-B*）按 Codex 的工具映射：`apply_patch` 的 `*** Add File:`、`*** Update File:`、`*** Delete File:`、`*** Move to:` 路径都必须在可写路径内且不在账本等受保护目录；shell 命令按与 Claude `Bash` 相同的解析（受保护目录的写入、`git push` 授权、合并命令形状、`gh auth switch` 等）；
  2. `approval_policy: never`：worker 不会弹出批准框等用户；
  3. hooks 不生效（`unseen`）时，主会话在 G-ACCEPT 中核对 `git status` 与 diff 范围（同 advisory），报告写明；
  4. 主会话线程不使用 `danger-full-access`：它在用户的 Codex app 中运行，权限由用户在 app 中选择（推荐 `workspace-write` 加按需批准；本机沙箱失败时 app 会请求批准）。
- 合并命令的放行（Claude 的 auto 模式规则，CC008 §6）在 Codex 上不需要：`danger-full-access` + `never` 不询问；把关全部在 PreToolUse 的 block list 中，规则与 Claude 相同。

## 3. 能力声明与配置校验

| 项 | 改动 |
| --- | --- |
| `HOST_INTEGRATIONS` | 加 `codex`；`capabilities` 的规则强度见 §2.3 |
| `SESSIONS["codex-app-server"]` | `interactive=True`、`prestart=True`（先建线程以待命说明跑一轮，派发时 `session_send` 投递任务书）、`wake="push"`（`session_send`）、`dispatch_window=False`、`user_direct_chat=True`、`timer=False`、`detach=False` |
| `PERMISSION_NAMES["codex"]` | `ask` → `read-only` + `on-request`；`edits` → `workspace-write` + `never`；`auto`、`full` → `danger-full-access` + `never`（§2.4）。worker 默认 `auto` |
| 配置校验（DN003 §4） | `host_integration: codex` 时：`roles.orchestrator.session` 与 `roles.worker.session` 须为 `codex-app-server`；`routine.enabled` 须为 `false`（CX006 §1）；评审器与 worker 同为 GPT 时沿用“同一模型”警告。`host_integration: claude-code` 时 worker 不能用 `codex-app-server`（混合组合，CX006 §1） |
| 账本与契约 | 不新增事件类型：绑定、预启动、标题与归档沿用现有事件；新增三个 MCP 工具（`session_launch`、`session_send`、`session_apply`）与 `whoami` 的两个字段，都是只增（compatibility.md） |
| Dashboard | Codex 会话的链接显示线程 ID 与 `codex resume <ID>`（没有桌面 app 的深链接，CX018）；改 Dashboard 前按任务书先告诉主会话 |
