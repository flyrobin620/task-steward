# CP008 Copilot app 上的护栏

- 状态：设计草案（T404，待用户确认）
- 实现：[DN008 校验原则](../DN008-guardrails.md) · 宿主无关的核心改造：[DN049 §3.4](../DN049-host-neutral-core.md)
- 相关：[CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · Claude Code 的对应文档 [CC008](../claude-code/CC008-guardrails.md)

## 1. 目标

规则与 Claude 宿主相同：CC008 §3 的 block list（CC-B1–CC-B12）与 §4 的提醒（CC-S*）由第 2 步改写为对中性动作的规则（DN049 §3.4），Copilot 只提供解析与输出（`HookCodec`）。本文写 Copilot 的工具名、hook 输入与输出、失败方式，以及 Copilot 没有对应物的部分。规则编号沿用 CC 编号，拒绝信息与 escape 的做法相同（CC008 §3 末尾）。

## 2. 失败方式

- Copilot 的 `preToolUse` 出错时拦下工具（fail-closed，T403 H7）。DN008 §8 第 2 条要求护栏出错时放行，所以核心入口捕获一切异常并让 codec 输出“放行”（DN049 §3.4），Python 不存在或无法启动时由包装脚本 `tsw-hook.ps1` 输出放行，找不到 tsw 运行时由启动器输出放行（CP006 §1）。
- 超时：App 按 hook 定义的 `timeoutSec` 处理，超时放行（T403 H7）；tsw 的 hook 注册 20 秒。
- 规则强度：hooks 实测能拒绝（CP001 §3.2 第 3 项），但在项目信任之前启动的运行实例中项目 hooks 没有运行；用户级插件的 hooks 是否受影响待第 3 步实测（CP001 §4 V1），不成立时声明 `advisory`，G-ACCEPT 增加写入范围核对（DN006 §7）。

## 3. 解析：Copilot 的工具与 hook 输入

`preToolUse` 的输入有两种形状，codec 都要解析（CP001 §3.3 第 5 条）：

- 逐个调用：`{sessionId, cwd, timestamp, toolCallId, toolName, toolArgs, traceparent}`；
- 一批调用：`{sessionId, cwd, toolCalls: [{id, name, args}, …]}`：逐个判断，任何一个被拒就整批拒绝，拒绝信息写明是哪个调用。

工具到中性动作（DN049 §3.4）：

| Copilot 工具（`preToolUse` 中的名字） | 中性动作 | 取目标 |
| --- | --- | --- |
| `create`、`edit` | `WriteFile` | `toolArgs.path` |
| `apply_patch` | `WriteFile` | 补丁正文中每个 `*** Add File:`、`*** Update File:`、`*** Delete File:`、`*** Move to:` 后的路径（相对路径按会话目录解析） |
| `powershell`（以及运行时提供的其他 shell 工具） | `RunCommand` | `toolArgs.command`，按 PowerShell 分词（与 CC008 的 Bash / PowerShell 规则相同的分词，见 `tsw/host/shell.py`） |
| `view`、`grep`、`glob` | `ReadFile` | 路径（只用于 CC-B12：Dashboard 令牌目录） |
| `create_session` | `StartSession` | `project_id`、`name`、`workspace_type`（CC-B9 的 Copilot 版本：会话名必须是已落账、代次有效的 attempt 或例行会话代次） |
| `save_session_automation` | `ScheduleTimer` | 提示正文（CC-B8 的 Copilot 版本：见下） |
| `<server>-<tool>`（MCP 工具） | `McpCall` | 服务器与工具名（tsw 自己的工具由 `mcp-gate` 把关，护栏不重复） |
| 其他 | `Other` | 放行 |

- **只看解析出的目标**：hook 能看到完整的工具参数（实测 `create_session` 的 prompt 中出现标记字符串也被探针拦下）。规则只对上表解析出的路径与命令判断，不对整段参数文本匹配，否则任务书或 prompt 中提到的命令会让建会话被误拦。
- **路径**：去掉 `\\?\` 前缀后规范化；App 建的 worktree 在数据目录之外，CC-B3–CC-B7 中“任务的 worktree”取登记的 worktree（DN049 §3.2）。
- **CC-B8 的 Copilot 版本**：App 已经给定时触发的提示加 `<session_automation>` 包裹（实测），能与用户消息区分，所以不要求提示以 `<scheduled-task>` 开头；规则改为只检查 worker 不建定时（worker 的唤醒由主会话与例行会话负责）。
- **CC-B2 的 Copilot 版本**：保护的是 render 生成的 `copilot/plugin/**`、`AGENTS.md` 与 `.github/skills/**`（数据目录中），而不是 `.claude/settings*.json`。

## 4. 输出与放行

- 拒绝：`{"permissionDecision": "deny", "permissionDecisionReason": "<规则编号>：<正确做法>"}`，模型收到 `Denied by preToolUse hook: <理由>`（实测）。
- 放行：输出 `{}`（不改变 App 的权限判断）。
- 注入：`additionalContext`（CC-S* 的提醒在 `agentStop` 中给出，与 CC012 §2 相同）。
- **没有 auto 模式规则**：Claude 宿主中 tsw 已把关的动作（worker 合并、例行会话的工具）靠用户设置中的 auto 模式规则放行（CC008 §6）。Copilot 的 worker 以 `kickoff.permission_mode: "auto"` 运行（CP013），App 不再逐次批准，tsw 不写任何 App 设置；被 tsw 规则允许的动作由 App 的权限模式决定，tsw 不在 `preToolUse` 中返回 `allow` 去越过 App 的批准（不放宽 tsw 不检查的动作，与 CC008 §6 同一原则）。
- `permissionRequest` hook 不注册：它在每次需要批准时触发，tsw 不替用户批准。
