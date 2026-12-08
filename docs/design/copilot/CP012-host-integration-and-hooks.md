# CP012 Copilot app 宿主集成与 hooks

- 状态：已确认（T404）；第 3 步实现：T406（§3）
- 实现：[DN012 宿主集成](../DN012-host-integration.md) · 宿主无关的核心改造：[DN049](../DN049-host-neutral-core.md)
- 相关：[CP006 插件与 render](CP006-plugins.md) · [CP008 护栏](CP008-guardrails.md) · Claude Code 的对应文档 [CC012](../claude-code/CC012-host-integration-and-hooks.md)

## 1. 宿主集成 `copilot`

`plugins.host_integration: "copilot"`（DN049 §3.7）。实现在 `tsw/hosts/copilot/`，提供 DN049 §3.1 的 `HostIntegration`：

| 接口 | Copilot 的做法 |
| --- | --- |
| `render_instructions` | 数据目录的 `AGENTS.md`（与 `CLAUDE.md` 同源）、项目 skill、`roles/worker.md` 的 Copilot 版本（CP006 §2） |
| `render_tools`、`render_guards` | 生成 tsw 的 Copilot 插件：MCP 注册与 hooks（CP006 §1） |
| `text_slots`、`vocabulary` | 说明中的宿主段落与工具名（CP006 §3） |
| `hook_codec` | Copilot 的 hook 输入与输出（§2、CP008 §3） |
| `call_identity` | §2.2 |
| `install_plugin`、`update_plugin`、`remove` | 安装、更新、卸载用户级插件（CP006 §1、§5） |
| `apply_user_settings` | 不写 App 的设置；返回“无需改动”（Copilot 没有 Claude 的 auto 模式规则，放行由护栏的 `allow` 完成，CP008 §4） |

`HostCaps.enforcement`：hooks 实测能拒绝（CP001 §3.2 第 3 项），声明 `enforced`；V1 不成立时改为 `advisory`（CP001 §4）。

## 2. hooks

### 2.1 事件

Copilot 的 hook 事件与 Claude 的对应（输入字段多为驼峰；`agentStop` 中的 `stop_hook_active` 例外）：

| Copilot 事件 | 对应 Claude | 角色 | 行为 |
| --- | --- | --- | --- |
| `sessionStart`（`source`: `new` / `resume`） | SessionStart | 全部 | 与 CC012 §2 相同：识别角色、主会话领取租约与注入摘要、worker 注入本会话信息与说明更新提示、例行会话注入例行指令。`source: "resume"` 的主会话另外提示运行 `sync` 补发（CP010 §3 第 4 条） |
| `userPromptSubmitted` | UserPromptSubmit | worker、主会话 | 与 CC012 §2 相同；按 CP013 的消息来源识别，只记录用户的 turn 中的消息（`input.session_message`）；`qq:` 提醒 |
| `preToolUse` | PreToolUse | 已登记会话 | 护栏（CP008） |
| `preMcpToolCall` | —（Claude 没有） | 全部 | 返回 `metaToUse`：`tsw/sessionId`（输入的 `sessionId`）与 `tsw/cwd`，只对 tsw 自己的 MCP server（`serverName` 为插件注册的名字）注入（§2.2） |
| `postToolUse` | PostToolUse | 例行会话 | 与 CC019 §2 相同的取数缓存（WorkIQ 的 Copilot 工具名见 CP019） |
| `agentStop` | Stop | 主会话、worker | 与 CC012 §2 相同（`stop_hook_active` 防循环）；一轮来源按 CP013 的识别 |
| `sessionEnd` | — | — | 不依赖：App 退出时不可靠（实测） |
| `permissionRequest`、`userPromptTransformed`、`postToolUseFailure` | — | — | 不注册 |

每次工具调用 App 都要为每个注册的事件起一个 hook 进程（实测约 0.7–2 秒），所以 `preToolUse` 只注册一次、在 tsw 内部按工具分派；`postToolUse` 只给例行会话的取数工具用（matcher 不可用时在 tsw 内部直接放行）。

### 2.2 身份

| 调用 | 会话 ID 的来源 | 不用的来源 |
| --- | --- | --- |
| hook | 输入的 `sessionId` | hook 进程环境中的 `COPILOT_AGENT_SESSION_ID`（实测对应运行时进程，不是当前会话） |
| MCP | `_meta` 中的 `tsw/sessionId`（`preMcpToolCall` 注入，实测正确）；没有时用 MCP 进程环境的 `COPILOT_AGENT_SESSION_ID`（实测每个会话一个 MCP 进程，值正确） | — |
| 会话目录 | hook 输入的 `cwd`、`_meta` 的 `tsw/cwd`、`COPILOT_SESSION_CWD`；去掉 `\\?\` 前缀后规范化 | — |

App 的会话还有第二个 ID（`project_session_id`，“either id resolves”）；tsw 只登记 `create_session` 返回、hooks 与 MCP 看到的会话 ID。

MCP 注册带 `TSW_HOST=copilot`，由 Copilot 插件的 `call_identity` 解析（DN049 §3.3）。

### 2.3 注入的文字

`sessionStart` 与 `userPromptSubmitted` 返回 `additionalContext`（实测会进入模型上下文）；注入内容与 Claude 相同，由核心生成，宿主相关的词取自 `vocabulary`（DN049 §3.6）。

## 3. 第 3 步的实现记录（T406）

- `tsw/hosts/copilot/__init__.py`：`Copilot`（宿主集成）、`CopilotApp`（会话适配器）、`register()`；`call_identity` 先读 `_meta` 的 `tsw/sessionId` 与 `tsw/cwd`，没有时读 MCP 进程环境的 `COPILOT_AGENT_SESSION_ID` 与 `COPILOT_SESSION_CWD`，都去掉 `\\?\` 前缀。`HostCaps`：`enforced`（CP001 §4 V1 的实测见 CP001 §5），`dashboard_delivery` 与 `update_on_app_close` 为 false（`session_inbox()`、`app_process()` 为 None），`turns()` 不读 App 的记录（一轮的来源由 hook 记下的包装决定，CC008 CC-S6 的退路）。
- 注册的事件：`sessionStart`、`userPromptSubmitted`、`preToolUse`、`preMcpToolCall`、`postToolUse`、`agentStop`（CP006 §6 第 4 条：后两个在 PowerShell 中先过滤）。`sessionStart` 的首条提示取自输入的 `initialPrompt`，绑定标记在其中时按 DN049 §3.3 关联。
- `apply_user_settings` 写的是 tsw 的 hooks 文件与 MCP 服务器（CP006 §6 第 1、2 条），不是 App 的设置；`auto_mode_rules()` 为空。
- T423（DN049 §8）：`HookCodec.local` 带核心入口已解析的数据目录与环境，批量 `preToolUse` 用它们逐个进入核心入口（CP008 §5 第 1 条）。
