# CP012 Copilot app 宿主集成与 hooks

- 状态：已确认（决定 [0008](../../decisions/0008-guardrails-own-data-and-tools-only.md)、[0009](../../decisions/0009-retire-pr-guard.md)；原 T404/T406 实现记录保留于 §3）
- 实现：[DN012 宿主集成](../DN012-host-integration.md) · 宿主无关的核心改造：[DN049](../DN049-host-neutral-core.md)
- 相关：[CP006 插件与 render](CP006-plugins.md) · [CP008 护栏](CP008-guardrails.md) · [CP030 自我更新](CP030-self-update.md) · Claude Code 的对应文档 [CC012](../claude-code/CC012-host-integration-and-hooks.md)

## 1. 宿主集成 `copilot`

`plugins.host_integration: "copilot"`（DN049 §3.7）。实现在 `tsw/hosts/copilot/`，提供 DN049 §3.1 的 `HostIntegration`：

| 接口 | Copilot 的做法 |
| --- | --- |
| `render_instructions` | 数据目录的 `AGENTS.md`（与 `CLAUDE.md` 同源）、项目 skill、`roles/worker.md` 的 Copilot 版本（CP006 §2） |
| `render_tools`、`render_guards` | 生成 tsw 的 Copilot 插件：MCP 注册与 hooks（CP006 §1） |
| `text_slots`、`vocabulary` | 说明中的宿主段落与工具名（CP006 §3） |
| `hook_codec` | Copilot 的 hook 输入与输出（§2、CP008 §3） |
| `call_identity` | §2.2 |
| `session_inbox` | 通过 App 1.6+ 自带的命令行 `github.exe` 向运行中的会话投递 Dashboard 消息（§2.4） |
| `install_plugin`、`update_plugin`、`remove` | 安装、更新、卸载用户级插件（CP006 §1、§5） |
| `apply_user_settings` | 不写 App 的设置；返回“无需改动”（Copilot 没有 Claude 的 auto 模式规则，放行由护栏的 `allow` 完成，CP008 §4） |

`HostCaps.enforcement`：hooks 实测能拒绝（CP001 §3.2 第 3 项），声明 `enforced`；V1 不成立时改为 `advisory`（CP001 §4）。

**worker 开 PR**（DN002 §3.6）：主仓库默认用 App 内置的 `create_pull_request`，使用 App 为该仓库配置的账号。内置工具只能操作当前会话的仓库与分支；附加仓库或需要显式选择账号时，按 `gh-account` 在 PowerShell 中用 `gh pr create`。无论哪种入口，标题都须保留任务 ID（CP013）。这不改变推送、合并或查看 CI 时的账号核对。

## 2. hooks

### 2.1 事件

Copilot 的 hook 事件与 Claude 的对应（输入字段多为驼峰；`agentStop` 中的 `stop_hook_active` 例外）：

| Copilot 事件 | 对应 Claude | 角色 | 原生 `matcher` 与行为 |
| --- | --- | --- | --- |
| `sessionStart`（`source`: `new` / `resume`） | SessionStart | 全部 | 无 `matcher`（每会话启动一次）。与 CC012 §2 相同：识别角色、主会话领取租约与注入摘要、worker 注入本会话信息与说明更新提示、例行会话注入例行指令。`source: "resume"` 的主会话另外提示运行 `sync` 补发（CP010 §3 第 4 条） |
| `userPromptSubmitted` | UserPromptSubmit | worker、主会话 | 无 `matcher`（每轮一次）。与 CC012 §2 相同；按 CP013 的消息来源识别，只记录用户消息（`input.session_message`）；`qq:` 提醒 |
| `preToolUse` | PreToolUse | 写文件（全会话零锁纯路径）；宿主控制工具（已登记会话） | **原生 matcher**（见下方代码块）：仅匹配文件编辑工具（走零锁纯路径 `CC-B1`/`CC-B2`，不在 `<TSW_HOME>` 下不查身份不抢锁直接放行）与低频宿主控制工具；内置开 PR、只读、搜索、Shell 与全部 MCP 工具在 `preToolUse` 上 **0 触发**（见 [CP008 §3](CP008-guardrails.md)） |
| `postToolUse` | PostToolUse | 例行会话、worker、主会话 | **原生 matcher**（见下方代码块）：仅匹配 `workiq-fetch` 与 `ask_user`，其余工具由宿主直接跳过，不启动 PowerShell 或 Python。例行会话缓存 `workiq-fetch`；worker 捕获内置 `ask_user` 结果（只记录 `accept`，经 `additionalContext` 返回编号或降级提示）；主会话保留兼容提示（[CP016 §3](CP016-native-ask-user.md)） |
| `agentStop` | Stop | 主会话、worker | 无 `matcher`（每轮一次）。与 CC012 §2 相同（`stop_hook_active` 防循环）；一轮来源按 CP013 识别 |
| `preMcpToolCall` | —（Claude 没有） | — | **已移除注册**（T504 r4 桌面 App 1.8.0 实测 `new`、`/mcp reload`、`resume` 下每会话独立 MCP 进程环境变量 `COPILOT_AGENT_SESSION_ID`/`COPILOT_SESSION_CWD` 100% 准确，彻底消除所有 MCP 调用的 PowerShell 进程启动；codec 与 `call_identity` 仍保留兼容读取旧接线 `_meta`，见 §2.2） |
| `sessionEnd` | — | — | 不依赖：App 退出时不可靠（实测） |
| `permissionRequest`、`userPromptTransformed`、`postToolUseFailure` | — | — | 不注册 |

可复制的原生 `matcher` 正则（桌面 App 1.8.0 隔离探针已验证通过并默认写入 `hooks/task-steward.json`，`TSW_COPILOT_NATIVE_MATCHER=0` 可紧急回退）：

```text
preToolUse:  create|edit|str_replace_editor|write|apply_patch|create_session|save_session_automation|ask_user|answer_session_input
postToolUse: workiq-fetch|ask_user
```

**实测状态与取舍（T504 r4，2026-12-19 桌面 App 1.8.0）**：`preToolUse` 与 `postToolUse` 原生 `matcher` 已实测通过并默认开启、`preMcpToolCall` 经 `new`/`/mcp reload`/`resume` 实测后已移除注册，日常只读、搜索、Shell 与除 `workiq-fetch` `postToolUse` 外的 MCP 工具调用在工具级 hooks 上全部达到 **0 进程启动**，且文件编辑走零锁纯路径快路（不加载 `tsw.cli`、不读配置、不建 SQLite、不抢 `commit.lock`）；`exec`/`args` 在桌面 App 1.8.0 实测缺失可执行文件与非零退出码均为 **fail-closed**，按 DN008 §8 故障放行要求继续保留内联 PowerShell 兜底包装（仅在少数命中工具时启动）；不再需要 `.NET 10 Native AOT` 或常驻进程。

### 2.2 身份

| 调用 | 会话 ID 的来源 | 不用的来源 |
| --- | --- | --- |
| hook | 输入的 `sessionId`（注：文件写 `CC-B1`/`CC-B2` 路径不在 `<TSW_HOME>` 下时无需解析身份） | hook 进程环境中的 `COPILOT_AGENT_SESSION_ID`（实测对应运行时进程，不是当前会话） |
| MCP | 直接取 MCP 进程环境的 `COPILOT_AGENT_SESSION_ID`（桌面 App 1.8.0 实测 `new`、`/mcp reload`、`resume` 均每会话独立进程且值准确，已移除 `preMcpToolCall` 注册）；`_meta` 中的 `tsw/sessionId` 保留优先兼容读取 | — |
| 会话目录 | hook 输入的 `cwd`、`_meta` 的 `tsw/cwd`、`COPILOT_SESSION_CWD`；去掉 `\\?\` 前缀后规范化 | — |

App 的会话还有第二个 ID（`project_session_id`，“either id resolves”）；tsw 只登记 `create_session` 返回、hooks 与 MCP 看到的会话 ID。

MCP 注册带 `TSW_HOST=copilot`，由 Copilot 插件的 `call_identity` 解析（DN049 §3.3）。

### 2.3 注入的文字

`sessionStart` 与 `userPromptSubmitted` 返回 `additionalContext`（实测会进入模型上下文）；注入内容与 Claude 相同，由核心生成，宿主相关的词取自 `vocabulary`（DN049 §3.6）。

### 2.4 Dashboard 投递（`session_inbox`）

`HostCaps.dashboard_delivery` 为 true，`session_inbox()` 返回 `tsw.hosts.copilot.session_inbox`，供 Dashboard 的回答提问（DN025）、新建任务（DN026）与验收对话框（DN024）直接把用户确认的原话送进运行中的 Copilot app 会话。

1. **命令行定位**：按顺序查找 GitHub Copilot app 1.6+ 自带的命令行：环境变量 `TSW_COPILOT_GITHUB`（测试替身用，值为 `off` 或 `none` 时视为不存在）→ `%LOCALAPPDATA%\Programs\GitHub Copilot\github.exe` → `PATH` 中的 `github`。找不到时 `targets()` 返回空列表，`deliver()` 返回 `unsupported` 与引导提示（前端隐藏无效的「重新发送」按钮、保留原话并提供一键复制，由用户在 GitHub Copilot app 会话中直接粘贴）。
2. **会话存活检查**（`targets`）：不经 shell 直接执行 `github session status --json -- <会话 ID>`（Windows 下带 `CREATE_NO_WINDOW`，超时 30 秒，关闭标准输入）。退出码为 0 且 JSON 中 `archived`、`archived_at` 均不为真时返回目标条目；否则返回空列表。
3. **消息投递**（`deliver`）：
   - 先拒绝含空字符（NUL）的输入并返回 `failed`，再执行 `github session status --json -- <会话 ID>` 核对会话存在且未归档：退出码非 0、会话已归档或无法启动查询时，尚未发出任何消息，返回 `not_running`。
   - 再执行 `github session send -- <会话 ID> <消息>`（用 `--` 隔开参数，避免以 `-` 开头的内容被当作选项；`CREATE_NO_WINDOW`、超时 30 秒、`stdin=DEVNULL`）。退出码为 0 且标准输出给出 `Message sent to …` 回执时返回 `written`；退出码非 0 且明确提示权限/参数拒绝返回 `failed`、明确提示会话不在运行或已归档返回 `not_running`；超时、缺少回执或其余无法证明未提交的非零退出一律返回 `unknown`（绝不自动重发）。
4. **标记与 hook 联动**：`github session send` 投递的消息由 App 作为用户消息进入目标会话（CP001 §7.5），经 `userPromptSubmitted` hook 处理：回答提问的 `[TaskSteward Dashboard 答复 <问题编号>]` 由 hook 剥离并记为 `input.session_message` 关联该问题；验收对话框与新建任务的标记由主会话 hook 识别并引导处理。因 Copilot app 任何一轮都能新建会话（`dispatch_window` 为 false），hook 注入与主会话 skill 不附带“非用户 turn 不能新建会话 / 须用备用会话”的限制，Dashboard「新建任务」也不再显示备用会话池缺失警告。
5. **安全边界**：投递仅能由 Dashboard 已通过回环地址、令牌 cookie、`X-TSW-Token` 及 `Host`/`Origin` 校验的接口触发，会话本身不可触发；所有子进程调用以参数列表执行、不经 shell，不记录或传递凭据。

## 3. 实现记录

- `tsw/hosts/copilot/__init__.py`：`Copilot`（宿主集成）、`CopilotApp`（会话适配器）、`register()`；`call_identity` 先读 `_meta` 的 `tsw/sessionId` 与 `tsw/cwd`，没有时读 MCP 进程环境的 `COPILOT_AGENT_SESSION_ID` 与 `COPILOT_SESSION_CWD`，都去掉 `\\?\` 前缀。`HostCaps`：`enforced`（CP001 §4 V1 的实测见 CP001 §5），`dashboard_delivery` 为 true（`session_inbox()` 为 `tsw.hosts.copilot.session_inbox`，§2.4），`update_on_app_close` 为 false（`app_process()` 为 None），`mcp_reload` 为 true（支持 `/mcp reload` 原地重载 MCP，见 [CP030](CP030-self-update.md)），`turns()` 不读 App 的记录（一轮的来源由 hook 记下的包装决定，CC008 CC-S6 的退路）。
- 历史与现行接线（T406 → T504 r4）：注册 `sessionStart`、`userPromptSubmitted`、`preToolUse`、`postToolUse`、`agentStop` 五事件；`T504 r4` 已在桌面 App 1.8.0 实测通过后为 `preToolUse` 与 `postToolUse` 默认启用原生 `matcher` 并移除 `preMcpToolCall` 注册（保留 PowerShell 兼容过滤与故障放行包装，因 `exec`/`args` 实测为 fail-closed，且 codec 仍兼容旧接线的 `preMcpToolCall`，见 CP008 §5 与 CP006 §6 第 4 条）。`sessionStart` 的首条提示取自输入的 `initialPrompt`，绑定标记在其中时按 DN049 §3.3 关联。
- `apply_user_settings` 写的是 tsw 的 hooks 文件与 MCP 服务器（CP006 §6 第 1、2 条），不是 App 的设置；`auto_mode_rules()` 为空。
- T423（DN049 §8）：`HookCodec.local` 带核心入口已解析的数据目录与环境，批量 `preToolUse` 用它们逐个进入核心入口（CP008 §5 第 1 条）。
