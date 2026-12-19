# 0008 护栏边界收口：tsw 只保护自己的数据和工具

- 状态：已接受（2026-12-18，用户在 T504 会话中确认：M-T504-6、M-T504-7、M-T504-10、M-T504-11）；第 2 条中保留 CC-B14 的部分已被 [0009](0009-retire-pr-guard.md) 取代
- 适用：TaskSteward 的护栏原则（[DN008](../design/DN008-guardrails.md)）与各宿主 hooks 集成（[CC008](../design/claude-code/CC008-guardrails.md)、[CC030](../design/claude-code/CC030-self-update.md)、[CP008](../design/copilot/CP008-guardrails.md)、[CP012](../design/copilot/CP012-host-integration-and-hooks.md)、[CP006](../design/copilot/CP006-plugins.md)）

## 背景

2026-11-08 的 DN008 / CC008（T242 草案）虽确立了“单用户可信、只防诚实 agent 犯错（C 类）、易用性优先、block list”的方向，但代码中的 `tsw/guard/rules.py` 与 `tsw/host/shell.py` 仍保留了全量 `writable_roots` allow-list、Shell 写入路径解析、可执行文件求哈希、hook 侧重复 CLI 拦截以及只读工具 `CC-B12`（保护只存 SHA-256 哈希的 `tsw-dashboard-secret` 目录）。在 GitHub Copilot app（GHCP）宿主下，因未启用原生 `matcher` 且额外挂载 `preMcpToolCall`，导致本机所有会话（含非 tsw 普通会话）在 100% 的工具调用上冷启动 PowerShell + Python 并抢占账本独占锁 `commit.lock`，单次读工具中位数耗时达 1,856 ms（T486 实测），进而衍生出 T498 / T500 / T501 / T502（`.NET 10 Native AOT` + `DN052` 双只读快照）的重型性能优化链。

2026-12-18，用户取消 T500 / T501 / T502 并启动 T504 从第一性原理重审 hooks 与 `preToolUse` 定位：确认一般文件读写与任意命令执行的安全检查属于 Agent App 自身（如 Claude Code 的 `auto` 分类器、Copilot 沙箱、Codex `sandbox`）与用户显式权限选择（如 `bypassPermissions`），tsw 不应越界替宿主审查业务代码与 Shell 命令。

## 用户原话（2026-12-18，T504）

| 时点与来源 | 原话 |
| --- | --- |
| 主会话发起 T504 | “T502和所有关于hook, pretool的task都取消，起一个新task，用neon，研究一下overall的情况，具体看我们在T502的最后的discussion，我们似乎pretool的defend太过了，比如我们是不是要确保任意文件和命令的执行被tsw的规则过一遍？这个不是agent app自己的事情吗？比如claude code的auto mode本来就有检查，如果用户选择开了bypass permissions也是客户的选择我们应该尊重啊？” |
| T504 会话 `M-T504-6` | “如果我想做C+第二层（事前防误写，preToolUse CC-B1），结构上合理吗？” |
| T504 会话 `M-T504-7` | “记录原则：tsw只保护自己的数据和工具。然后按照我们说的修改设计给我review” |
| T504 会话 `M-T504-10`（`Q-T504-3`） | “不挂 Shell：只用文件工具零锁 CC-B1 + 账本摘要链兜底” |
| T504 会话 `M-T504-11`（`Q-T504-4`） | “设计确认通过，走自评审与设计文档 PR 合并（并补充决定记录）” |

## 决定

1. **确立总原则：tsw 只保护自己的数据和工具。** 业务仓库的任意文件读写、临时目录访问、任意 Shell 命令执行与一般操作风险，全部交还给 Agent App（权限模式、分类器、沙箱）与用户的显式权限选择（如 `bypassPermissions`），tsw 不在 `preToolUse` 中拦截。
2. **`preToolUse` 收口为两类极窄防线（通过宿主原生 `matcher` 精确过滤）**：
   - **tsw 自有数据目录事前防误写（零锁纯路径快路径）**：文件编辑工具仅检查目标路径是否落入 `<TSW_HOME>` 下的 tsw 自有目录（`CC-B1`）或 tsw 生成的宿主配置文件（`CC-B2`）。目标不在 `<TSW_HOME>` 下时**不查身份、不开 SQLite、不抢 `commit.lock`，直接放行**；彻底废除业务 `writable_roots` allow-list、`CC-B3` 与 `session-state/<id>/files/` 特例豁免。
   - **破坏 tsw 流程与来源不变量的少数低频宿主控制工具**：仅保留 `CC-B8`（定时工具）、`CC-B9`（delegated 建会话先落账，切至 `workdeck` direct provider 后自然退役）、`CC-B10`/`CC-B11`（仅附着于已挂钩的宿主工具）及 GHCP 专有的 `CC-B13`（禁 `answer_session_input`）、`CC-B14`（禁 worker 内置 `create_pull_request`）、`CC-B15`（禁主会话原生 `ask_user`）。
3. **不挂 Shell，退出只读与令牌读拦截**：
   - 彻底不向 `Bash` / `PowerShell` 挂 `preToolUse`，后续实现中删除 `tsw/host/shell.py` 及 `CC-B4`–`CC-B7`（远端交付交由任务书、GitHub 分支保护/账号隔离与 `G-SUBMIT` 后置核验把关；CLI 写命令由 `tsw/cli.py` 自身入口拦截；投影领先于账本、同序号摘要不一致及增量事件校验失败由 `reduce_to` 检出，已投影历史事件损坏由全链 `tsw ledger audit` 检出，尚未投影的完整尾部事件丢失可能无法检出，摘要链亦不覆盖 `config/`、生成文件或外部直接改写的 `state.sqlite` 业务表行）；
   - 彻底退役 `CC-B12`（`tsw-dashboard-secret` 只存 SHA-256 哈希、无明文令牌），只读、搜索、Shell 与普通 MCP 工具在 `preToolUse` 上实现 **0 触发**（例外仅限 Claude Code 的 `mcp__ccd_session__start_session`，以及 `postToolUse` 为例行会话保留的 `workiq-fetch` / `mcp__workiq__fetch`）。
4. **优化 GHCP 其他高频 hooks**：`postToolUse` 改用原生 `matcher`（仅匹配 `workiq-fetch` 与 `ask_user`）；`preMcpToolCall` 待桌面 App 1.8.0 复核每会话 MCP 进程环境变量（`COPILOT_AGENT_SESSION_ID` / `COPILOT_SESSION_CWD`）跨 `resume` 与 `/mcp reload` 稳定后移除；桌面 App 1.8.0 实测确认原生 `matcher`（含并行调用形态）与 `exec`/`args` 后切换为无 PowerShell 壳直启精简 Python 入口。
5. **正式终止 `T502`（`.NET 10 Native AOT` 与 `DN052` 双只读快照）**：收口后只读/搜索/Shell 与普通 MCP 工具在 `preToolUse` 上零触发、业务文件编辑零锁零 SQLite，共享 `commit.lock` 并发竞争前提消失，不再引入跨语言构建链、双语言等价护栏实现与三锁离线排空快照协议。

## 后果

- `DN008`、`CC008`、`CC030`、`CP008`、`CP012`、`CP006` 按本决定完成修订并在同一次 PR 中同步渲染 HTML；备选方案按长期偏好 `P-5` 归入 `DN008 附录 A`、`CC008 附录 B`、`CP008 附录 A` 与 `CP006 附录 A`。
- **设计批准不等于实现批准**（`AGENTS.md` 第 3 节）：本 PR 只合并设计文档与本决定记录，不修改生产代码；后续生产代码瘦身与 GHCP 桌面 App `1.8.0` 前置探针（`CP008 §5`）另起实现任务执行。
- 退役编号 `CC-B3`–`CC-B7`、`CC-B12` 不再复用；`T501` 的 `F-T501-1` 与 `T500` 的 `F-T500-3` 建议在主会话中驳回关闭，`F-T500-1` / `F-T500-2` 降级为低优先通用账本运维项。
