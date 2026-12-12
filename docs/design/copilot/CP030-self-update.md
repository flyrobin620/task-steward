# CP030 GitHub Copilot app 上的自我更新

- 状态：已确认（T451，M-T451-1）
- 实现：[DN030 自我更新](../DN030-self-update.md) · [DN031 终端一条命令更新](../DN031-host-update-command.md) · 宿主无关的核心扩展：[DN049 §11](../DN049-host-neutral-core.md)
- 相关：[DN003 §3.6](../DN003-unified-config.md) · [CP006 插件与 render](CP006-plugins.md) · [CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · Claude Code 对应文档：[CC030](../claude-code/CC030-self-update.md)、[CC031](../claude-code/CC031-host-update-command.md)

## 1. 实测结论（GitHub Copilot app 1.7.0 / 运行时 1.0.124-3）

DN030 §1 的自我更新原则在 GitHub Copilot app（下称 GHCP app）中的载入时机与热更新边界。依据为 2026-12-11 的两项实测：

1. **主会话原地重载实测**：用户在 GHCP app 1.7.0（运行时 1.0.124-3）主会话输入框执行 `/mcp reload` 后，立即调用 `whoami`，`runtime.started_at` 从 `01:35:25Z` 刷新为 `12:44:26Z`，证明主会话可在不退出 app、不断开会话的前提下原地重启 `tsw` MCP server 进程。
2. **隔离运行时受控实测**：在临时 `COPILOT_HOME` 目录中直接启动本机 GHCP app 1.7.0 实际使用的运行时二进制 `%LOCALAPPDATA%\copilot-sdk\cli\1.0.124-3\copilot-runtime.exe --server --stdio --no-auto-update --no-auto-login`，挂载探针 MCP server（返回进程 PID、启动时间、磁盘版本文件与 `mcp-config.json` 环境变量）与个人 hooks（`<COPILOT_HOME>/hooks/task-steward.json`，记录 `sessionStart` 与 `preMcpToolCall` 的版本标签并注入 `_meta`），实测结果如下：

| 实测场景 | 实测命令 / RPC | 观察到的输出（实测事实） | 结论 |
| --- | --- | --- | --- |
| 基线会话 S1（磁盘 `v1`） | `createSession` + `session.mcp.callTool("probe", "ping")` | `pid: 55128`，`version: "v1"`，`meta.probe/hookTag: "v1"`；`sessionStart` 记录 `tag=v1` | 启动时载入磁盘 `v1` 的 MCP 与 hooks |
| 磁盘改写为 `v2` 后，S1 不重载 | `session.mcp.callTool("probe", "ping")` | `pid: 55128`，`version: "v1"`，`meta.probe/hookTag: "v1"` | 运行中会话不自动热读 MCP 代码或 `hooks/*.json` |
| S1 执行 `/mcp reload`（`session.mcp.reload`） | `session.mcp.reload` → `callTool`；另测修改 `mcp-config.json` 后 `session.mcp.reload` | `pid: 55128 → 17676`，`version: "v1" → "v2"`，`cfg_tag: "cfg_v1" → "cfg_v2"`；**但 `meta.probe/hookTag` 仍为 `"v1"`** | **`/mcp reload` 原地重启本会话 MCP 进程并重读 `mcp-config.json`，但不重载已运行会话的 `hooks/*.json`** |
| `extensions_reload`（`session.extensions.reload`） | 查 `copilot help extensions`、`extensions_manage(list)` 与 `session.extensions.reload` | 仅管理 Node.js 扩展（`~/.copilot/extensions/`、`.github/extensions/` 与插件 `extension.mjs`），与 `~/.copilot/hooks/*.json` 无关 | **`extensions_reload` 不影响个人 hooks** |
| 修改 `hooks/task-steward.json` 后新建会话 S2（同运行时进程）与 S3（新运行时进程） | `createSession` → `sessionStart` & `callTool` | S2：`sessionStart` 与 `preMcpToolCall` 均为 **`tag=v2`**，MCP `version: "v2"`；S3：均为 **`tag=v2`** | **新建会话自动加载新版 `hooks/*.json` 与 MCP，无需重启 app** |
| S1 在新运行时进程中恢复（模拟重启 app） | `resumeSession(S1)` → `sessionStart(source: "resume")` & `callTool` | `sessionStart` 与 `preMcpToolCall` 均为 **`tag=v2`**，MCP `version: "v2"` | 重启会话 / app 后已有会话切到新版 hooks |
| 运行时内部 `session.customizations.reload` | `session.customizations.reload` → `callTool`；核对 `copilot help commands` | 内部 RPC 返回 `hooks: reloaded` 且后续 `hookTag` 变为 `"v2"`；但 `1.0.124-3` 未向用户暴露对应斜杠命令或工具 | 仅作底层观察记录，自我更新不依赖该内部 RPC |

**各内容在 GHCP app 中的载入与生效表**：

| 内容 | 何时载入 | 拉取 / `render` 后怎样生效 |
| --- | --- | --- |
| `tsw` 命令行 | 每次新起 Python 进程，从检出导入 | 拉取后立即生效 |
| hooks 的 Python 逻辑（`tsw/guard/rules.py`、`tsw/host/guard.py`、`tsw/hosts/copilot/hooks.py`） | 每次 hook 经 `task-steward.json` 中的 PowerShell 单行新起 Python 进程 | 拉取后立即生效（包括已运行会话） |
| `tsw` MCP server 进程与 `~/.copilot/mcp-config.json` | 会话启动时启动常驻进程（每个会话独立进程） | **主会话输入框执行 `/mcp reload` 原地重启**（新代码与 `mcp-config.json` 均生效，不中断运行中的 worker 与例行会话，不丢失主会话上下文）；新创建的 worker 自动使用新版 |
| 个人 hooks 配置 `~/.copilot/hooks/task-steward.json`（事件列表、过滤器、PowerShell 包装，来自 `tsw/hosts/copilot/install.py`） | 会话启动/恢复时读入并缓存 | `render` 更新磁盘文件后：**新建会话自动生效**；`/mcp reload` 不重载已有会话的 hooks；已有运行中会话若需立即用新 hooks 则重启会话或 GHCP app，否则可不打断 |
| 数据目录 `.github/skills/*` 与 `roles/worker.md` | 读文件时；新 worker 的 prompt 开头 | `render` 后主会话重读已用过的 skill；新 worker 直接用新版 `roles/worker.md`，已有 worker 由 hook 提示重读 |
| 数据目录 `AGENTS.md`（来自 `tsw/hosts/copilot/integration.py` 的 `AGENTS_MD`） | 会话开始、`/compact` 时读取 | `render` 后按 `update.instructions`（默认请用户输入 `/compact`；`/mcp reload` 不重读 `AGENTS.md`） |
| Dashboard 常驻服务 | 服务进程启动时导入 | `tsw dashboard restart` 原地重启 |
| 用户设置规则（`host_rules`） | GHCP 无 Claude 的 auto 模式规则 | 无动作 |

## 2. `reload_mcp` 生效方式与边界

### 2.1 宿主能力与配置

- **能力声明**：`HostCaps` 新增 `mcp_reload: bool = False`（DN049 §11）。`Copilot` 声明 `mcp_reload=True`，`ClaudeCode` 保持 `False`。
- **配置项 `update.reload`**（DN003 §3.6）：新增取值 `reload_mcp`。
  - 当配置宿主的 `caps.mcp_reload` 为 `False` 时，配置校验拒绝 `update.reload: "reload_mcp"`。
  - `DEFAULTS["update"]["reload"]` 保持 `"restart_host"`（Claude Code 行为零改动）。
  - `Copilot.default_config()` 显式写入 `"update": {"reload": "reload_mcp", "auto_on_app_close": False}`。
  - **已有 Copilot 数据目录自动兼容**：升级前已初始化、未在 `config/task-steward.json` 中显式设置 `update.reload`（来源为 `default`）的 Copilot 数据目录，加载配置时自动派生为 `"reload_mcp"`（`source: "derived"`，沿用 `roles.routine.permission_mode` 已有派生模式）；用户若在配置中显式指定 `"restart_host"` 或 `"new_session"`，照常尊重用户配置。

### 2.2 零中断更新 vs 需终端与重启 app 的边界

| 情形 | `terminal.recommended` | 执行路径 | 对运行中会话的影响 |
| --- | --- | --- | --- |
| 常规更新：运行时代码（MCP）、skill、worker 说明、Dashboard、`mcp-config.json`、hooks 逻辑 | `false` | **主会话一站式零中断完成**：预览 → `git merge --ff-only` → 读新版流程 → `tsw host render` → 重读 skill → `tsw dashboard restart` → 记生效前记录 → 请用户在主会话输入 `/mcp reload` → 下一轮 `whoami` + `update-plan` 验证并记账 | **零中断**：运行中的 worker 与例行会话继续执行；主会话上下文保留；新派发的 worker 自动使用新版运行时 |
| 包含 `~/.copilot/hooks/task-steward.json` 接线变动（`tsw/hosts/copilot/install.py` 改动或已安装副本 `differs` 含 `hooks`） | `false`（不强制重启） | 同上，主会话完成 `render` + `/mcp reload`；同时明确提示用户：**新会话自动生效；`/mcp reload` 不重载已有会话的 hooks，已有运行中会话若需立即使用新 hooks 请重启会话或 GitHub Copilot app，否则可不打断** | **默认零中断**；需要旧会话立即用新 hooks 时由用户按需重启 |
| 包含 `AGENTS.md`（`instructions`）改动（单独改动，或与 MCP 运行时同改） | `false` | 主会话完成 `render` 后，按 `update.instructions` 请用户输入 `/compact`（若配置为 `reload` 且 `update.reload` 为 `reload_mcp`，因 `/mcp reload` 不重读 `AGENTS.md`，退回 `compact`）；若同时改了 MCP 运行时，则同时给出 `reload`（`/mcp reload`）与 `instructions`（`/compact`） | 仅主会话按需 `/mcp reload` 与 `/compact`，不中断其他会话 |
| **投影版本变更（`ledger_rebuild`）** | **`true`**（`reasons: ["ledger_rebuild"]`） | 预览阶段即停下不快进，请用户在会话外终端运行 `tsw host update`，确认后重建投影并**完全退出再重新打开 GitHub Copilot app**，重启后回主会话验证 | 必须重启 app：重建后所有会话中的旧 MCP 进程都会拒绝新投影，单个会话的 `/mcp reload` 无法重载运行中的 worker 与例行会话 |
| 用户显式将 `update.reload` 设为 `restart_host` | `true`（`reasons: ["reload"]`） | 走终端 `tsw host update` + 重启 app（沿用 DN031） | 重启 app |

## 3. 代码、skill 与提示文案改造

1. **`tsw/host/update_plan.py`**：
   - `NOT_IN_MCP` 加入 `tsw/hosts/copilot/hooks.py`（MCP server 永不导入，由既有单元测试核对；改动 hook 逻辑拉取即生效）。
   - `categorize` 在配置宿主为 Copilot（或其声明了 `AGENTS_MD` 模板）时，对 `tsw/hosts/copilot/integration.py` 识别仅 `AGENTS_MD` 模板改动的 `instructions` 分类（不混入 Claude Code 宿主判断）。
   - `actions()` 按宿主能力与配置生成动作：
     - `reload` 在 `mode == "reload_mcp"` 时：`who: "user"`、`impact: "session"`，`how` 说明在主会话输入框输入 `/mcp reload` 原地重载 MCP（零中断）；若同时检测到 hooks 接线变动（`tsw/hosts/copilot/install.py` 在变动文件中，或 `state.plugin.copies` 的 `differs` 含 `"hooks"`），附加可选字段 `hooks_changed: true` 并在 `how` 中给出分级提示。
     - 仅有 hooks 接线变动而无 `reload` 动作时，附加一条不阻塞的手动提示动作 `hooks_notice`（`impact: "none"`、`who: "user"`、`pending: false`、`manual: true`），给出同样的分级提示。
     - `reread_skills` 的 `how` 按宿主 `skills_dir` 显示 `.github/skills/<名>/SKILL.md`（Claude Code 保持 `.claude/skills/<名>/SKILL.md` 不变）。
     - `instructions` 在 `update.instructions == "reload"` 且 `reload_mode == "reload_mcp"` 时退回 `compact`；当 `reload_mode == "reload_mcp"` 且同时含 `instructions` 改动时，同时输出 `reload` 与 `instructions`（因 `/mcp reload` 不重读 `AGENTS.md`）。
   - `needs_app_restart` 与 `terminal_advice` 保持以 `ledger_rebuild`、`mode == "restart_host"` 与用户侧 `host_rules` 为准：`reload_mcp` 天然不推荐终端、不要求重启 app。
2. **`tsw/host/self_update.py`**：
   - `_session_steps` 支持 `mode == "reload_mcp"`：未发生 `ledger_rebuild` 时，剩余步骤输出“在主会话输入框输入 `/mcp reload` 原地重载 tsw MCP server（不中断运行中的 worker 与例行会话）”并在 `hooks_changed` 或存在 `hooks_notice` 时追加 hooks 分级提示；发生 `ledger_rebuild` 时照旧输出完全退出并重新打开 GitHub Copilot app。
3. **`tsw/host/update_skill.md` 与 `tsw/hosts/copilot/slots.md`**：
   - 仅在 `tsw/host/update_skill.md` 第 2 节外包裹新槽位标记（原文一字不改，Claude Code 渲染产物与 golden 快照逐字节不变）；
   - 更新 `tsw/hosts/copilot/slots.md` 的 `update-*` 槽位：说明 GHCP 下的 `/mcp reload` 零中断更新路径、`--running <runtime.commit>`（Copilot 的 `plugin_version` 为 null）、读新版流程时同步读 `tsw/hosts/copilot/slots.md`（或 render 后读 `.github/skills/tsw-update/SKILL.md`）、`hooks` 变动的分级提示以及 `ledger_rebuild` 走终端的边界。
4. **`tsw/hosts/copilot/integration.py` 与 `tsw/hosts/copilot/install.py`**：
   - 修正 `RENDER_RESTART` 与 `update_wiring` 的 `next` 文案，与 §1 实测事实一致（不再误称“新开始的一轮使用新的 hooks”或“MCP 必须下次启动才生效”）。

## 4. 与 Claude Code 的隔离边界

- `ClaudeCode.capabilities().mcp_reload` 保持 `False`；`DEFAULTS["update"]["reload"]` 保持 `"restart_host"`。
- `tsw/host/update_skill.md` 渲染给 Claude Code 的 `.claude/skills/tsw-update/SKILL.md` 及 `tests/fixtures/claude/golden/` **逐字节不变**。
- Claude Code 的 `update-plan` 输出（包括 `reread_skills` 路径、`reload` 的 `mode` 与 `how`、`terminal.recommended`）、`tsw host update`（CC031）与关闭 app 自动更新（CC033）完全不受影响。

## 附录 A：备选方案存档

| 备选方案 | 不采用的原因 |
| --- | --- |
| 借助运行时内部 RPC `session.customizations.reload` 原地重载 hooks | 1.0.124-3 未向用户暴露对应斜杠命令，也未向代理暴露工具；tsw 不能跨进程调用宿主内部私有 RPC |
| 只要 `~/.copilot/hooks/task-steward.json` 变动就令 `terminal.recommended = true` 强制重启整个 app | 实测新建会话已自动加载新 hooks，且大多数运行时更新仅需 `/mcp reload`；强制重启会无故打断全部运行中的 worker 与例行会话，违背零中断目标 |
| 直接把全局 `DEFAULTS["update"]["reload"]` 改为 `reload_mcp` | Claude Code 不支持原地重载 MCP，改全局默认值会破坏 Claude Code 的默认行为、配置校验与 golden 快照 |
