# CC013 Claude Code 会话适配器

| 适配器 | 用途 | 做法 |
| --- | --- | --- |
| `claude-app` | 主会话与 worker（interactive、delegated） | 创建、投递、停止、观察、对账分别用 app 的 `start_session`、`SendMessage`、`stop_session`、`get_session`、`list_sessions {linked:true}`；创建参数与平台约束见 [CC010 §2–§3](CC010-sessions.md)；中性权限映射 ask→default、edits→acceptEdits、auto→auto、full→bypassPermissions |
| `claude-headless` | 评审器（oneshot、direct） | tsw 启动的 `claude -p` 严格只读进程，调用约定见 [CC004](CC004-reviewer.md)。T325 的子代理评审器 `claude-subagent` 已在 T331 删除（CC004 附录 A） |

`claude-app` 的 interactive 动作：

| 动作 | `claude-app` |
| --- | --- |
| create | `start_session`（fresh、cwd 为 `attempt_start` 返回的执行目录或其中的仓库 worktree（CC006 §3）、use_worktree=false；prompt 为 `attempt_start` 返回的 `prompt`：worker 说明加待命说明（预启动）或启动指令（派发）） |
| deliver_brief | `SendMessage`（任何 turn 都可以；直接启动时由 `start_session` 的短指令 prompt 指向任务书路径，两阶段合一；正文不放进 prompt，见 [CC008 §6](CC008-guardrails.md)） |
| send | `SendMessage` |
| stop | `stop_session` |
| observe | `get_session` |
| find | `list_sessions {linked:true}` 按名称 |
| 会话地址（Dashboard 页面的会话链接，DN018 §1） | `claude://claude.ai/epitaxy/<session_ref>`：`session_ref` 是 app 的会话 ID（`local_…`），按 URL 路径段编码；点击由桌面 app 打开该会话 |
| 唤醒主会话 | push：worker `mcp__ccd_session_mgmt__send_message`，`session_id` 为 tsw 给出的当前持租主会话（DN010 §3）；兜底 side-sessions-event（只到原主会话） |
