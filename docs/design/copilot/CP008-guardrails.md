# CP008 Copilot app 上的护栏

- 状态：已确认（决定 [0008](../../decisions/0008-guardrails-own-data-and-tools-only.md)、[0009](../../decisions/0009-retire-pr-guard.md)；按 DN008“tsw 只保护自己的数据和工具”收口；原 T404/T406/T423 实测与实现记录保留于 §5）
- 实现：[DN008 校验原则](../DN008-guardrails.md) · 宿主无关的核心改造：[DN049 §3.4](../DN049-host-neutral-core.md)
- 相关：[CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · Claude Code 的对应文档 [CC008](../claude-code/CC008-guardrails.md)

## 1. 目标

按 [DN008](../DN008-guardrails.md) 确立的 **“tsw 只保护自己的数据和工具”** 原则，在 GitHub Copilot app（GHCP）上把 `preToolUse` 收口到极窄集合：

1. **保护 tsw 自己的数据（零锁纯路径快路径）**：文件编辑工具（`create`、`edit`、`str_replace_editor`、`write`、`apply_patch`）只检查目标路径是否落在数据目录 `<TSW_HOME>` 下的自有目录（`CC-B1`）或 render 生成文件（`CC-B2`）。目标不在 `<TSW_HOME>` 下时**不查身份、不开 SQLite、不抢** `commit.lock`**，直接放行**；不再执行业务仓库 `writable_roots` allow-list，也不再需要 `session-state/<id>/files/` 例外豁免。
2. **保护 tsw 运转依赖的低频宿主控制工具**：`create_session`（`CC-B9`）、`save_session_automation`（`CC-B8`）、`ask_user`（`CC-B15`、`CC-B11`）、`answer_session_input`（`CC-B13`）。
3. **彻底退出只读、搜索、Shell 与 MCP 工具的** `preToolUse` **拦截**：`view`、`grep`、`glob`、`rg`、`powershell`、`bash`、`shell` 及全部 `<server>-<tool>` MCP 调用均**不纳入** `preToolUse` `matcher`，在 `preToolUse` 上实现 **0 进程启动、0 ms 开销**（`postToolUse` 仅为例行会话的 `workiq-fetch` 与 worker 的 `ask_user` 保留）。规则编号沿用 CC 编号；已退役编号（`CC-B3`–`CC-B7`、`CC-B12`、`CC-B14`）不再复用。

## 2. 失败方式

- Copilot 的 `preToolUse` 命令 hook 在进程异常或非零退出时拦下工具（fail-closed，T403 H7），超时则始终放行（fail-open，见官方文档）。DN008 §8 第 2 条要求护栏出错时放行，所以入口捕获一切异常并输出 `{}`（放行），避免因护栏故障卡死会话。
- 超时：tsw 的 hook 注册 20 秒。
- 规则强度：用户级 hooks 在所有已信任与首轮会话中生效（CP001 §5 V1），声明 `enforced`（指 tsw 自身数据与上述宿主控制工具的机械检查覆盖，不是安全强度，DN008 §8）。

## 3. 解析：Copilot 的工具与 hook 输入

### 3.1 原生 `matcher` 过滤

按官方 Copilot hooks reference，`preToolUse` 原生支持按 `toolName` 全匹配正则的 `matcher` 字段（`^(?:PATTERN)$`）。原生 `matcher` 和 PowerShell 回退过滤使用同一份工具列表（原生匹配机制的实测见 §5）：

```text
create|edit|str_replace_editor|write|apply_patch|create_session|save_session_automation|ask_user|answer_session_input
```

不在该列表中的工具（全部只读/搜索 `view`/`grep`/`glob`/`rg`、全部 Shell `powershell`/`bash`/`shell`、全部 MCP 工具与其他内置工具）由宿主直接跳过，不拉起任何 hook 进程。

### 3.2 输入形状与工具到中性动作

`preToolUse` 的输入有两种形状，codec 均保持解析兼容（CP001 §3.3 第 5 条）：

- 逐个调用：`{sessionId, cwd, timestamp, toolCallId, toolName, toolArgs, traceparent}`；
- 一批调用：`{sessionId, cwd, toolCalls: [{id, name, args}, …]}`：逐个判断，任何一个被拒就整批拒绝，拒绝信息写明是哪个调用。

工具到中性动作（DN049 §3.4）：

| Copilot 工具（`preToolUse` `matcher` 内） | 中性动作 | 取目标 | 护栏规则与是否查账本 |
| --- | --- | --- | --- |
| `create`、`edit`、`str_replace_editor`、`write` | `WriteFile` | `toolArgs.path` / `file_path` / `filePath` | **零锁纯路径** `CC-B1`（`<TSW_HOME>` 自有 10 个目录）与 `CC-B2`（`<TSW_HOME>` 根目录的 `AGENTS.md`、`.github/skills/`、`copilot/plugin/`）；路径不在 `<TSW_HOME>` 下直接返回 `{}`，**不查身份、不开 SQLite、不抢** `commit.lock` |
| `apply_patch` | `WriteFile` | 补丁正文中每个 `*** Add File:`、`*** Update File:`、`*** Delete File:`、`*** Move to:` 后的路径（相对路径按会话目录解析） | 同上，逐个目标执行**零锁纯路径** `CC-B1`/`CC-B2` 检查 |
| `create_session` | `StartSession` | `project_id`、`name`、`workspace_type` | `CC-B9`（会话名必须是已落账、代次有效的 attempt 或例行会话代次；`tsw-main-*` 接班会话须指向 `control.host_project`）；`CC-B10`/`CC-B11`（pending/revoked/routine 禁建会话）。切至 `workdeck` direct provider（`DN051`）后自然退役 |
| `save_session_automation` | `ScheduleTimer` | 提示正文（`clear: true` 归 `Other` 放行） | `CC-B8`（App 已用 `<session_automation>` 包裹定时提示，不要求 `<scheduled-task>` 标记；仅拒绝 worker 设定时） |
| `ask_user`（内置提问工具） | `AskUser` | 工具名本身（不匹配 `tsw-ask_user` 或 `tsw-present_question`） | `CC-B15`（主会话所有轮次拒绝，防阻塞跨会话消息，改用 `tsw-present_question` + 普通回复，见 [CP016 §5](CP016-native-ask-user.md)）；`CC-B11`（例行会话拒绝）；worker 放行并由 `postToolUse` 捕获结果（CP016 §3） |
| `answer_session_input` | `AnswerPeerInput` | 工具名本身 | `CC-B13`（所有已识别角色一律拒绝，防止代答经子会话 `postToolUse` 伪造人类 `M-…`，见 [CP016 §3.3](CP016-native-ask-user.md)） |

- **只看解析出的目标**：规则只对上表解析出的路径与工具名判断，不对整段参数文本匹配，防止任务书或 prompt 正文触发误拦。
- **路径规范化**：去掉 `\\?\` 长路径前缀后规范化并与 `<TSW_HOME>` 比较。
- **已退役项（不再挂** `preToolUse`**）**：
  - `create_pull_request`（`CC-B14`）：所有角色均交由 App 判断。旧接线或批量输入中该调用归 `other`，不查身份；同批其他调用仍独立检查。worker 开 PR 的工具与标题约定见 [CP012 §1](CP012-host-integration-and-hooks.md)。
  - `powershell` / `bash` / `shell`：不再做 Shell 分词、文件写入路径解析、可执行文件哈希检查、CLI 拦截或 `git push` / `gh pr create` / `gh pr merge` 事前拦截；交付边界由任务书、GitHub 分支保护/账号隔离与 `G-SUBMIT` 后置核验把关，CLI 写命令由 `tsw/cli.py` 自身入口拦截。
  - `view` / `grep` / `glob` / `rg` 与 MCP 工具：取消 `CC-B12`（`tsw-dashboard-secret` 只存 SHA-256 哈希，无明文令牌）。
  - 业务仓库 `writable_roots` allow-list、`cwd_consistent`（保留 MCP 侧 `cwd_mismatch`）与 `session-state/<id>/files/` 特例豁免：业务路径写入交给宿主与用户选择，tsw 不再干预。

## 4. 输出与放行

- 拒绝：`{"permissionDecision": "deny", "permissionDecisionReason": "<规则编号>：<正确做法>"}`，模型收到 `Denied by preToolUse hook: <理由>`（实测）。
- 放行：输出 `{}`（不改变 App 的权限判断）。
- 注入：`additionalContext`（CC-S* 的提醒在 `agentStop` 中给出，与 CC012 §2 相同）。
- **没有 auto 模式规则**：tsw 不写 App 权限设置；被 tsw 规则放行的动作是否还需批准由 App 与用户决定，tsw 不在 `preToolUse` 中返回 `allow` 去越过 App 的批准。
- `permissionRequest` hook 不注册：tsw 不替用户批准。

## 5. 历史实现记录（T406 / T423）与 T504 r4 桌面 App 1.8.0 实测结果

`T406` 与 `T423` 在 `tsw/hosts/copilot/hooks.py`（`CopilotHookCodec`）落地的既有实现包括：单条与 `toolCalls[]` 批量分派（沿用核心入口解析的 `home`/`env`，T423 F-T406-1）、`tsw-main-*` 接班会话核对 `control.host_project`（T423 F-T406-8）、`HostCaps.timer_marked` 支撑 `CC-B8`（T423 F-T406-3）、App 注入块包装名转换（`<cross_session_message` / `<system_notification` / `<session_automation`）及首条 `<user_message>` 提取、`integration.is_generated` 支撑 `CC-B2`。

按 `T504 r4`（2026-12-19）在真实桌面 App `1.8.0` 隔离探针中的实测结果如下：

1. **桌面 App 1.8.0 原生** `matcher` **与并行调用形态（已通过，默认开启）**：在 3 个真实桌面会话共 30+ 次 `preToolUse` 与 `postToolUse` 派发中（含并行 2×`view` 与并行 `view`+`powershell`），App 1.8.0 100% 按逐条单发 `{toolName}` 载荷派发（`has_toolCalls=False`），未命中工具（`view`/`powershell`/`read_powershell`/`tsw-*`/`send_session_message` 等）均为 **0 进程启动**，命中工具（如 `ask_user`、`view` 探针）精准触发。因此默认写入原生 `matcher`（`TSW_COPILOT_NATIVE_MATCHER=0` 保留紧急回退），PowerShell 包装层仍保留同名过滤兼容旧运行时。
2. `exec`/`args` **无壳直启与故障放行前提（实测 fail-closed，保留 PowerShell 兜底壳）**：桌面 App 1.8.0 支持 `exec` + `args` 直启有效 Python，但实测 `exec` 指向缺失可执行文件或返回退出码 2 时，App 均**直接阻断工具（fail-closed）**，不满足 DN008 §8 故障放行红线。因此继续保留不依赖解释器的内联 PowerShell 兜底壳（配合默认开启的原生 `matcher`，95%+ 日常工具调用已 0 进程启动，见 [CP006 §1](CP006-plugins.md)）。
3. `preMcpToolCall` **移除复核（已通过，已移除注册）**：在真实桌面 App `1.8.0` 上经独立只读 MCP 探针实测，新建会话（`new`，`pid=272`）、原地重载（`/mcp reload`，新进程 `pid=67892`）与会话恢复（`resume`，新进程 `pid=64292`）3 种边界下，未注入任何 `_meta` 时进程环境变量 `COPILOT_AGENT_SESSION_ID` 与 `COPILOT_SESSION_CWD` 均 100% 存在且准确一致。因此新生成的 `hooks/task-steward.json` 已移除 `preMcpToolCall` 注册（彻底消除所有 MCP 调用的 PowerShell 进程启动）；codec 与 `call_identity` 仍保留对 `_meta` 的兼容读取，保障旧接线平滑升级。

## 附录 A：备选方案与 T502 终止存档（P-5）

见 [DN008](../DN008-guardrails.md) 附录 A。Copilot 宿主不再推进 `T502`（`.NET 10 Native AOT` + `DN052` 双只读快照）：启用原生 `matcher` 且文件写护栏改用零锁纯路径后，日常只读、搜索、Shell 与普通 MCP 工具在 `preToolUse` 上为 0 触发（`postToolUse` 仅保留 `workiq-fetch` 与 `ask_user`，见 [CP012 §2.1](CP012-host-integration-and-hooks.md)）、业务文件编辑零锁零 SQLite，极少数命中的写文件与宿主控制工具继续沿用保留故障放行的内联 PowerShell 兜底壳即可满足体验（§5 实测 `exec`/`args` 为 fail-closed），不再引入 C#/.NET 10 工具链、双语言等价规则维护与三锁离线排空协议。

## 附录 B：开 PR 的备选方案

- 强制 worker 用 `gh pr create`（T439）：与 App 默认使用内置工具的要求冲突，且 CLI 建的 PR 也可能被关联并覆盖标题（T507）。限制工具不能保住任务号。
- 每个附加仓库另建子会话：需要重新设计会话登记、归属和交付，且各宿主能力不同。当前沿用 DN039 的单 worker、多 worktree 方式。
