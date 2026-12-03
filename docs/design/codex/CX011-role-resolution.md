# CX011 Codex 上的角色解析

Codex 启动 MCP server 时不给线程 ID，但每次 `tools/call` 的 `_meta.threadId` 就是调用的线程 [实测]。`_meta` 由宿主写入，模型只能给 `arguments`，可信度与 Claude 的环境变量相同。

- MCP server 以 `TSW_HOST=codex` 注册，且环境中没有 `CLAUDE_CODE_HOST_SESSION_ID` 时，每次调用按 `_meta.threadId`（或 `x-codex-turn-metadata.thread_id`）解析身份，规则与 DN011 §1 相同：已绑定为 attempt 会话的线程是 worker，数据目录中的线程是主会话，绑定前在 attempt 目录中的线程以 `not_bound` 拒绝，`_meta` 中没有线程的调用视为未知会话。
- `tools/list` 发生在任何调用之前，没有线程可用：按目录列出（数据目录列主会话工具，attempt 目录列 worker 工具，例行目录列例行会话工具），只影响列表，不授权。
- 没有 `TSW_HOST`，或环境中已有会话变量时，忽略 `_meta`，行为与此前相同：Claude Code 路径不受影响。
- hooks：Codex 的 hook payload 带 `session_id` 与 `cwd`（Claude 格式）[推断，未实测，hooks 未被信任]；`tsw guard` 按同一字段取会话。
