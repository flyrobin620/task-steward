# CC011 Claude Code 上的角色解析

tsw MCP server 由用户级插件安装，每个会话启动一个进程。PoC 实测：MCP server 进程与 hooks 的环境变量都带有调用会话在 app 中的会话 ID（`CLAUDE_CODE_HOST_SESSION_ID`），进程 cwd 与 `CLAUDE_PROJECT_DIR` 都是会话目录。因此角色按会话 ID 精确解析：

- 新会话的 MCP server 在主会话绑定之前就已列出工具。实测 Claude Code 不会因 `notifications/tools/list_changed` 重新获取列表，所以待绑定会话的第一次列表就是 worker 的（DN011 §1）。
- worker 绑定后 MCP server 发出 `notifications/tools/list_changed`（客户端空闲时也由后台每 2 秒检查一次），客户端据此刷新工具列表。
- hooks 拿到同一个会话 ID（环境变量）以及 payload 中的内部会话 ID、cwd、权限模式。
- 备用会话（DN038）同样按会话 ID 解析：会话 ID 等于一个未认领的备用会话 → `spare` 角色；已认领为对话 → `none`（附编号）；派给任务后它是那个 attempt 的会话 → worker。尚未对账、会话目录是执行目录的根且有一个正在建立的备用会话时，`whoami` 为待绑定（`pending_role: spare`）。
- 例行会话（DN019）同样按会话 ID 解析：会话 ID 等于当前代次已绑定的例行会话 → 例行会话角色；等于旧代次的例行会话 → 已撤销。尚未绑定、但会话目录是数据目录下的 `routine/` 且有一个正在启动的代次时，与待绑定的 worker 一样，第一次工具列表就按例行会话列出，除 `whoami` 外的调用等绑定后才接受。
