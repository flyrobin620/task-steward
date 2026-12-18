# CC008 Claude Code 上的护栏

- 状态：已确认（T504 r2，决定 [0008](../../decisions/0008-guardrails-own-data-and-tools-only.md)；按 DN008 核心原则“**tsw 只保护自己的数据和工具**”收口：彻底取消 `Bash` 挂钩、Shell 解析、业务路径 `CC-B3` 与 `CC-B12`，文件编辑改用零锁纯路径 `CC-B1`/`CC-B2`；历史沿革含 T242–T395，退役规则归入附录 B）
- 日期：2026-11-08（2026-12-18 按 T504 r2 修订）
- 实现：[DN008 校验原则](../DN008-guardrails.md)
- 相关：[CC001 Claude Code 上的会话与 hooks](CC001-sessions-and-hooks.md) · [CC006 Claude Code 插件](CC006-plugins.md)

## 1. 目标

按 [DN008](../DN008-guardrails.md) 的总原则 **“tsw 只保护自己的数据和工具”**，在 Claude Code（桌面 app 与命令行）上实现极薄护栏：业务仓库的文件读写、任意 Shell 命令（含 `git`/`gh`）和一般风险全部交给 Claude Code 自己的权限模式、auto 分类器与用户显式选择（含 `bypassPermissions`）；tsw 只守自己的数据目录与极少数破坏 tsw 流程的宿主控制工具。

## 2. 分工

| 层 | 判断什么 | 是否 LLM | 在 Claude Code 中 |
| --- | --- | --- | --- |
| Claude Code 权限模式与 auto 分类器 | 一般风险：业务仓库文件读写、删除、写到意外的位置、任意 Shell 命令；一次调用是否出自用户意图 | 是（宿主的保护，不是 tsw 的护栏，DN008 §4 第 3 条） | 会话的权限模式；worker 建议使用 `auto`（`roles.worker.permission_mode`）；用户选 `bypassPermissions` 时由用户自行承担，tsw 不补锁 |
| tsw 生成的允许规则与 auto 模式规则 | 把“授权记录在 tsw 中”的合法动作从分类器误拦中移出 | 否 | 主会话：数据目录生成的 `permissions.allow`；worker：执行目录不带规则，只靠用户加入用户设置的 `autoMode.allow` 规则（install hint 给出，§6） |
| tsw hooks 的极窄 block list | 仅 tsw 自有数据目录（零锁纯路径）与极少数宿主控制工具（§3） | 否 | `PreToolUse` 调用 `tsw guard`（**不匹配** `Bash`**、**`PowerShell`**、只读与普通 MCP**） |
| tsw MCP 与状态机 | 角色、任务、租约、版本、G-*、用户来源、CLI 入口拒绝（DN008 §6） | 否 | MCP server 按角色列出工具；`run_tool` 的检查与各工具的守卫；`tsw/cli.py` 入口拒绝会话写 CLI |
| 事后发现 | 漏网的偏差（不保证事前阻断） | 部分 | 流程（确定性）：`ledger audit` 与 `reduce_to` 的摘要链、`G-SUBMIT` / `G-ACCEPT` 对评审 HEAD、合并授权与主分支 CI 的核对。内容（LLM）：主会话验收时判断 diff、PR 与合并后的 CI |

权限模式为 `bypassPermissions` 时没有分类器，一般风险没有宿主保护；这是用户自己的选择，tsw 不补上。

## 3. block list

`plugin/hooks/hooks.json` 中 `PreToolUse` 的原生 `matcher` 收窄为：

```text
Edit|Write|MultiEdit|NotebookEdit|mcp__ccd_session__start_session|CronCreate|ScheduleWakeup
```

**不挂** `Bash`**、**`PowerShell`**、**`Read`**、**`Grep`**、**`Glob` **与除** `start_session` **外的 MCP 工具**（全部 0 触发）；彻底删除 `tsw/host/shell.py` 命令行解析。

| 编号 | 会话 | 触发 | 是否查账本 / 抢锁 | 防的错误 | 拒绝信息中的正确做法 |
| --- | --- | --- | --- | --- | --- |
| CC-B1 | 所有（含无关会话，纯路径） | 编辑类工具（`Edit` / `Write` / `MultiEdit` / `NotebookEdit`）的目标在 `<TSW_HOME>` 的 `ledger/` `runs/` `todo/` `config/` `outbox/` `legacy/` `views/` `cache/` `locks/` `roles/` 中 | **否（零锁纯路径快路径）**：目标不在 `<TSW_HOME>` 下直接放行，不开 SQLite、不抢 `commit.lock` | 手工“修”账本或 `state.sqlite`、把报告直接写进 `runs/`、编辑配置文件 | 对应的 tsw MCP 工具：报告写在 `work/` 由 `submit` 导入；配置用 `config_change` |
| CC-B2 | 所有（纯路径） | 编辑类工具的目标是 `<TSW_HOME>` 根目录的生成文件或目录：`<TSW_HOME>/CLAUDE.md`、`<TSW_HOME>/.claude/settings*.json`、`<TSW_HOME>/.claude/skills/` 下文件（只按 `<TSW_HOME>` 根路径精确匹配，**不拦** `<TSW_HOME>/work/` 或外部业务 worktree 中用户自己的 `.claude/settings*.json`） | **否（零锁纯路径快路径）** | 误改 tsw 生成的数据目录说明、skill 或主会话权限设置（改动会被下次 render 覆盖或越过用户权限选择） | 修改来源后运行 `tsw host render`；权限问题告诉用户由用户决定 |
| CC-B8 | worker、主会话、例行会话 | `CronCreate` / `ScheduleWakeup` 的提示不以 `<scheduled-task>` 开头 | 是（极低频） | 定时提示到达时与用户消息无法区分：worker 的被记成用户答复（live `host-e2e` 实测），主会话的被当成用户 turn | 提示以 `<scheduled-task>` 开头、`</scheduled-task>` 结束 |
| CC-B9 | 主会话 | `start_session` 的会话名不是已落账、代次有效的 attempt，也不是正在启动的例行会话代次或 `spare_start` 已落账的备用会话（DN038）；`cwd` 就是数据目录本身（接班主会话，CC030 §1.4）时不拦 | 是（极低频） | 没有先 `attempt_start` / `routine_start` / `spare_start` 就建会话，或重复建会话（切至 `workdeck` direct provider `DN051` 后自然退役） | 先 `attempt_start`（例行会话先 `routine_start`，备用会话先 `spare_start`），用返回的会话名。**不可关闭** |
| CC-B10 | 已撤销 / 待绑定 / 未认领备用会话 | `start_session`、`CronCreate`、`ScheduleWakeup`（附着于已挂钩的宿主工具；MCP 写工具由服务端 100% 拒绝） | 是（极低频） | 已被替换或未绑定的会话建子会话或设定时 | 已撤销：回到主会话；待绑定：等主会话绑定；备用会话：只回复就绪 |
| CC-B11 | 例行会话 | `start_session`（附着于已挂钩的宿主工具；MCP 工具集已锁定仅例行表） | 是（极低频） | 例行会话越过 `routine_board` 自行建会话（DN019） | 只执行 `routine_board` 中的例行项；其余事项发消息交主会话 |

**已退役编号（不再复用，详见附录 B）**：`CC-B3`（业务主仓库检出路径拦截）、`CC-B4` / `CC-B5` / `CC-B6` / `CC-B7`（`Bash` 中 `git push` / `gh pr create` / `gh pr merge` 事前解析拦截）、`CC-B12`（`tsw-dashboard-secret` 读写拦截：该目录只存 SHA-256 摘要，无明文令牌）。

**escape**（DN008 §5 第 4 条）：每条拒绝信息以规则编号开头并给出正确做法。`CC-B8`（护 G-USER 用户消息来源不变量，防止无标记定时提示被误记为人类消息）与 `CC-B9`（状态机绑定前置条件）**不可关闭**；其余规则（`CC-B1`、`CC-B2`）可由用户在配置 `guardrails.disabled` 中关闭（权限类键，经主会话 `config_change` 按用户原话修改），用户亦总可在会话外自行执行。

**CC-B8 的背景**（自 DN016 §3 移入）：定时提示到达会话的方式与用户消息相同，`UserPromptSubmit` 的 payload 中没有区分来源的字段（live `host-e2e` 中，worker 用 CronCreate 设的唤醒提示被记成了用户消息，转交因此以 `user_responded` 被拒）。因此调用宿主的定时工具（`CronCreate`、`ScheduleWakeup`）时，提示必须以 `<scheduled-task>` 开头，PreToolUse hook 拒绝其他写法；带这个标记的消息与其他注入消息一样不记录。主会话记下用户 turn（CC-S6）之后，同样的规则也用于主会话（T244）：不带标记的定时提示会被当成用户本人的 turn。

**失败方式**：hook 内部异常时放行并在 stderr 报告（DN008 §8 第 2 条）。

## 4. 其他 hooks

| 编号 | hook | 行为 | 归类 |
| --- | --- | --- | --- |
| CC-S1 | SessionStart | 识别角色；主会话领取租约并注入 attention 摘要（让出过租约的会话不领取，只注入只读说明，DN010 §4，T254）；worker 注入任务、任务书路径与可写路径，并指向会话提示语开头的 worker 说明与数据目录副本（回传与唤醒规则在其中，T276）；待绑定会话提示等待绑定 | 保留（不是拦截） |
| CC-S2 | UserPromptSubmit（worker） | live worker 的任务不是 `accepted` / `cancelled` / `archived` 时（T262 前只在有待答问题时），把用户消息原文记为 `input.session_message` 并告诉 worker 编号，可用于登记答复（`user_answer`）或需求变更（`requirement_change`，DN034 §2）；去掉宿主前置的 `<system-reminder>`（T241）；以注入标记开头的消息不记，标记表见 [CC018 §1](CC018-workdeck.md)（`<agent-message` 为 T288 加入：worker 搜集偏好候选时启动的子代理交回结果，之前被记成了用户消息；`[Cross-session idle notice]`、`[Cross-session delivery notice]` 与会话首条提示的两个标记为 T332 加入）；workdeck 投递的消息没有标记，与用户输入同样记录（DN018 §4） | 保留。前置 reminder 的修复是必需的：本任务中用户在 worker 会话的回复以 `<system-reminder>` 开头，`main` 上的实现把它当成注入消息没有记录，worker 因而无法登记答复 |
| CC-S3 | UserPromptSubmit（worker） | 检测 `[report]` 并提示回传 | 保留 |
| CC-S4 | Stop（主会话） | 本会话可以持有租约（没有被另一个主会话的有效租约排除、没有让出过租约）时：有未处理的回传、到期未转交的问题、失效的例行会话（`attention` 的 `routine` 为 `stale`，提示给它发消息重新设定）、待处置的 worker 会话标题与归档（`attention` 的 `sessions`，DN037，提示按 tsw-orchestrate skill 处理；T272）、进程不在运行而待核对的备用会话（`attention` 的 `spares.verify`，DN038，提示 `get_session` 后 `spare_check`，不归档；T380）或要退役的备用会话（`attention` 的 `spares.retire`，DN038，提示归档后 `spare_close`；T363）时阻止结束一次；这一轮是用户的 turn（CC-S6）且 `attention` 的 `needs_prestart` 非空、备用会话池还差几个（`spares.needs`，T363）或例行会话需要启动（`missing`）时也阻止一次，提示为列出的任务预启动（DN035）、补充备用会话（DN038）、启动例行会话（DN019 §2）。几条原因合在一条提示里，`stop_hook_active` 时不再阻止 | 保留；预启动提醒为 T244 新增，例行会话提醒为 T243 新增，备用会话的核对提醒为 T380 新增 |
| CC-S5 | Stop（worker） | 评审进行中时阻止结束一次；记录 `worker.turn_ended` | 保留 |
| CC-S6 | UserPromptSubmit 与 Stop（主会话） | 判断这一轮是不是用户本人的 turn。Stop 时按这一轮的 `prompt_id` 从 transcript 读出开始这一轮的条目，来源（`origin.kind`，没有 `origin` 时 `turnOrigin`）为 `human` 时是，其他来源（workdeck、其他会话、app 唤醒、定时任务等）都不是（CC018 §1）；一轮中途注入的消息不是开始条目，不改变判断。读不到时用 UserPromptSubmit 记下的正文判断：它把每条提示按 CC-S2 的同一规则（去掉前置 `<system-reminder>` 后为空或以注入标记开头的不是用户的话）与 `prompt_id` 按到达顺序追加到数据目录 `cache/turns/<会话>.json`，Stop 取这一轮开头那条（`prompt_id` 与 Stop 相同的第一条），读取后即删除；hook 没有看到开头的一轮（没有 `UserPromptSubmit`）因此不算用户的 turn。读不到而按正文算作用户的 turn 时，CC-S4 的提醒写明宿主不允许在 workdeck 开始的一轮创建会话，主会话说明后结束 | T244 新增；T332 workdeck 一轮的说明；T338 Stop 时读出来源；T343 按开始条目的来源判断，中途注入不再改写（F-T338-1） |
| CC-S7 | SessionStart（例行会话） | 注入例行会话指令（CC019） | T243 新增 |

**CC-S4 预启动提醒的背景与 escape**：只有用户本人的 turn 能创建会话（CC010 §3）。2026-11-07 主会话登记了等待依赖的任务后，没有在之后的用户 turn 里为它预启动，用户提醒后才补上；之后要等用户再发消息才能创建，依赖链因此停住。Stop hook 的 payload 不说这一轮由谁触发，所以由 CC-S6 判断：从宿主记录读出开始这一轮的条目来源，读不到时用一轮开始时记下的正文判断。提醒只在用户的 turn、本会话没有被另一个主会话的有效租约排除（另一个会话持有租约时本会话不能预启动）、列表非空时出现，每轮最多一次。escape：用户要求先不开始、或预启动确实不合适时，主会话说明原因后直接结束（第二次 Stop 带 `stop_hook_active`，不再阻止）；用户也可以关闭预启动（`scheduling.prestart.enabled`）。标记只是缓存：写入失败且读不到宿主记录时这一轮不提醒，不影响其他行为（DN008 §8 第 2 条）。

## 5. 现有校验逐项归类

归类：**保留** = 按现状，只改措辞；**简化**；**删除**；**改写** = 由 §3 的某条 block list 规则取代。

### 5.1 hooks 守卫（`tsw/host/guard.py`、`tsw/guard/rules.py`、`tsw/host/shell.py`）

| 现有校验 | 归类 | 理由 |
| --- | --- | --- |
| 编辑类工具写入 `<TSW_HOME>` 自有目录（`ledger/` `runs/` `todo/` `config/` `cache/` 等）与根目录生成文件（`CLAUDE.md`、`.claude/settings*.json`、`.claude/skills/`） | 简化为**零锁纯路径** `CC-B1`、`CC-B2` | tsw 自己的数据与生成产物；按 `<TSW_HOME>` 根路径精确匹配（不拦业务 worktree 中用户自己的设置），目标不在受保护路径下直接放行，不查身份、不开 SQLite、不抢 `commit.lock` |
| worker 编辑类工具的目标必须在可写根内（含 `CC-B3` 主仓库检出、`memory_file`） | **删除** | 属于业务与一般文件边界，按 DN008“tsw 只保护自己的数据和工具”交还宿主权限模式与用户选择 |
| Bash / PowerShell 写入路径与自有目录解析（整套 `tsw/host/shell.py`） | **删除** | 不再对 Shell 命令挂 `PreToolUse`；一般命令交给宿主分类器/沙箱与用户选择；投影领先于账本、同序号摘要不一致及增量事件校验失败由 `reduce_to` 检出，已投影历史事件损坏由 `tsw ledger audit` 全链检出，尚未投影的完整尾部事件丢失可能无法检出（摘要链不覆盖 `config/`、生成文件及外部直接改写的 `state.sqlite` 业务表行） |
| 文本兜底与 `import tsw` 拒绝 | 删除（T284 已删除） | 误拦只读命令与开发 tsw 自身的 worker |
| `git push` / `gh pr create` / `gh pr merge` 命令行事前拦截（原 `CC-B4`–`CC-B7`） | **删除**（T504 r2） | 不再解析任意 Shell 命令；远端交付由任务书、GitHub 分支保护/账号隔离与 `G-SUBMIT` 后置核验（合并授权、`merged_head == reviewed_head`、主分支 CI `success`）把关 |
| 会话中运行 `tsw` 写入口与 `tsw guard`（hook 一侧） | **删除** | 写 CLI 已由 `tsw/cli.py`（`_check_host_session`）与 `tsw/direct.py` 入口自身拦截（§5.2、§5.5）；`tsw guard` 拦截只为对抗 B 类伪造 |
| 对可执行文件求哈希（`policies.executable_hashing`） | **删除** | 通用约定，不是 tsw 特有职责 |
| hook 侧 `cwd_consistent` 拦截 | **删除** | 打断过多；MCP 写工具的 `cwd_mismatch` 校验保留（§5.3） |
| `CC-B12`（Dashboard 令牌目录 `tsw-dashboard-secret` 读写拦截） | **删除**（T504 r2） | 目录中只保存令牌的 SHA-256 摘要、无明文令牌（DN022 §1）；不为它保留读/写 hook 拦截 |
| 已撤销 / 待绑定 / 未认领备用会话 / 例行会话拒绝 `start_session` 与定时 | 简化保留为 `CC-B10`、`CC-B11` | 附着于已挂钩的宿主控制工具；MCP 写工具由服务端 100% 拒绝 |
| 主会话 `start_session` 须是已落账的会话名 | 保留为 `CC-B9` | 走错步骤（切至 `workdeck` direct provider `DN051` 后自然退役） |
| 定时提示须带 `<scheduled-task>` | 保留为 `CC-B8` | 实测误认来源 |
| 会话消息记录、`[report]`、Stop、SessionStart | 保留为 `CC-S1`–`CC-S7` | — |
| hook 异常时放行 | 保留 | DN008 §8 第 2 条 |

### 5.2 身份与角色解析（`tsw/host/identity.py`、`tsw/cli.py`）

| 现有校验 | 归类 | 理由 |
| --- | --- | --- |
| 按 `CLAUDE_CODE_HOST_SESSION_ID` 解析角色：worker、已撤销（不回落为主会话）、主会话、待绑定、其他 | 保留 | 每个会话拿到正确的角色、工具与上下文；措辞从“防冒充”改为这一点 |
| 会话目录只作一致性检查 | 保留 | — |
| 已登记会话中 CLI 只开放 `HOST_CLI_COMMANDS`，其他命令以 `host_session_cli` 拒绝 | 保留 | tsw 自己的接口：用 `tsw tool run --role …` 代替 MCP 会让角色、租约由参数声明（走错步骤）；拒绝信息指向 MCP 工具。例外：`host render` 主会话可以运行（用户确认由 skill 约束），其他任何会话都拒绝（CC030 §2，T282） |
| 租约记录机器标识 | 保留 | 状态漂移 |
| 不在 prompt 中放 token | 保留 | 理由改为“没有必要：会话 ID 已足够区分角色” |

### 5.3 按角色开放 MCP 工具（`tsw/host/mcp.py`、`tsw/machine/base.py`）

| 现有校验 | 归类 | 理由 |
| --- | --- | --- |
| 工具列表按角色给出；调用时再查角色 | 保留 | 接口语义（DN008 §6） |
| worker 只能操作自己的任务、必须是当前 attempt 绑定的 live 会话 | 保留 | 对象错误、状态漂移 |
| worker 只能读授权读取集合（`read_scope`） | 删除 | 用户 2026-11-08 决定放宽（DN008 §12）：读取不会写错状态；授权读取集合改为推荐起点（DN043 §3.2） |
| worker 写工具要求会话目录一致（`cwd_mismatch`） | 保留 | 会话建在了错误目录（绑定错误） |
| 主会话写工具要求租约（G-LEASE） | 保留 | — |
| `expected_version`、`command_id` 内容不同则拒绝 | 保留 | — |
| 权限类配置键须附用户原话，绑定修改前文件摘要；一条原话只能授权一次修改（`source_reused`） | 保留 | 摘要绑定不够：用户批准开启推送、随后撤销并回退后，文件回到原内容，旧批准的摘要再次匹配，agent 可能误用已撤销的批准（对象错误，现有测试覆盖这一序列）。一次性检查防住它 |
| 正式导入须先同参数演练、附用户原话；一条原话只授权一次导入 | 简化 | 决定对象改为 `["import", "orchestrator-agent", <摘要>]`，摘要覆盖导入参数与快照内容（`snapshot_sha256`）；演练、用户批准与正式导入须对应同一份快照，换了快照就要重新演练并重新问用户（对象错误）。“一条原话只授权一次导入”的检查保留（与配置修改相同）；旧对象（不含摘要）在过渡期仍接受 |
| 接管须附用户原话；配置无效时只开放配置工具；worker 不能改配置 | 保留 | — |

### 5.4 状态机守卫（`tsw/machine/guards.py`）

G-PLAN、G-DEP、G-LEASE、G-SLOT、G-RES、G-WINDOW、G-ONE-ATTEMPT、G-PAUSE、G-SUBMIT、G-ACCEPT 与迁移合法性全部保留（DN008 §6）。G-USER 简化：`VerifiedSource` 的 `principal` 改为可选，不再校验、不再称“已核实”。

### 5.5 用户来源

| 现有校验 | 归类 | 理由 |
| --- | --- | --- |
| `VerifiedSource` 必需 `channel` `principal` `message_ref` `text` 与一致的 `target` | 简化 | `principal` 可选（DN008 §9） |
| 主会话代答、worker 回执、超时不满足 G-USER | 保留 | — |
| `user_answer` 必须引用 hook 记录的、同一任务同一问题同一会话的消息 | 保留 | 理由改为“答复以用户原话为准”，删去“worker 不能伪造答复” |
| 主会话不能记录 `in-session` 来源；worker 会话中的原话不能授权改配置 | 保留 | 对象错误：用户在 worker 会话中回答的是本任务的问题；修改全局配置（含 `guardrails.disabled`）须在主会话或其他用户渠道经用户原话执行 |
| `teams-chat`：按消息 ID 精确读回、发送者为本人（未实现） | 删除 | 只对抗他人冒充；答复登记只核对“问题仍待答、回复对应到问题编号”，并按发送时记下的消息 ID 排除 tsw 自己发出的卡片与提醒，避免把它们误记为用户答复（DN008 §9；在 T243 的 `teams-chat` 渠道中实现） |
| `hub-portal`：owner 认证（未实现） | 简化 | owner 认证是门户自己的访问控制，不属于 tsw |
| 只有 `pending` 且上下文绑定一致时 T12 生效，其余记为迟到答复 | 保留 | 即“问题仍待答” |
| 用户直接操作（`user-cli`、`status-app`，DN021）只由会话外的 tsw 命令记录 | 新增（2026-11-10；T504 r2 统一由 CLI 入口把关） | 命令行看到宿主会话环境变量（`CLAUDE_CODE_HOST_SESSION_ID` 或 `CLAUDECODE` 等）即在 CLI 入口拒绝这些命令，不看会话角色；其余非只读 `tsw` 命令同样由 `tsw/cli.py` 的 `_check_host_session` 拒绝（DN011 §1），不再由 `PreToolUse` 解析 `Bash` 重复拦截 |

### 5.6 账本与其他

| 现有校验 | 归类 | 理由 |
| --- | --- | --- |
| 摘要链（`checksum` / `prev`）、`ledger audit`、投影与账本不一致时拒绝写、重建前审计、备份 manifest、未知事件类型停止归约 | 保留 | 措辞改为“检测截断、损坏与意外修改”，删去“防篡改” |
| 报告草稿须在本 attempt 的 `work/` 中；评审输出按 schema 解析；评审模型须与配置一致；导入快照路径不越界；配置与任务书的输入校验 | 保留 | 对象错误、跳过评审、输入错误 |

此处原有的内容已移到独立文档：[CC030 Claude Code 上的自我更新](CC030-self-update.md)。

### 5.7 安装脚本 `tsw setup`（T305）

用户 2026-11-19 决定（DN009 §8）：安装要能全在会话中完成。`tsw setup install` / `uninstall`（其中运行 `dashboard install` / `open` / `uninstall` 与 `host render`）按下表放行；直接运行这些命令的规则（CC030 §2）不变。实现见 [CC009 §6](CC009-install.md)。

| 调用者 | `tsw setup install` / `uninstall` |
| --- | --- |
| 会话外的终端 | 运行 |
| 角色为 none 的会话（第一次安装时还没有数据目录，或会话不在任何数据目录中） | 运行 |
| 主会话 | 运行（升级、修复、卸载） |
| worker、例行会话、已撤销、待绑定 | 拒绝（`host_session_cli`，由 `tsw/cli.py` 的 `_check_setup_command` 在 CLI 入口直接拦截；T504 r2 起不再由 `PreToolUse` 解析 `Bash`） |

只读的 `tsw setup check` / `plan` / `verify` / `models` 与 `tsw reviewer models`（评审模型列表，DN041）任何会话都可以运行；`tsw reviewer set` 是用户本人的操作，任何会话中都拒绝（DN021）。令牌仍不出现在任何输出中（CC022），会话拿不到能登录 Dashboard 的东西。写用户设置与登记计划任务时由宿主请用户批准，tsw 不为 `tsw setup` 生成允许规则。

## 6. 允许规则与 auto 模式规则

用户 2026-11-07 决定：Claude app 的 auto 权限模式由分类器判断每次工具调用是否出自用户意图。它只认对话中用户本人的话，不认 tsw 的配置、账本与任务书，所以把派发 worker（`start_session`）、主会话代为决定、worker 按 `delivery.merge` 合并等 tsw 已经把关的动作当作未经授权而拒绝（live `host-e2e` 中出现）。对 tsw 自己把关的动作，`claude-code` 生成 Claude Code 的显式允许规则（`permissions.allow`），由 hooks 守卫与 MCP 工具的授权检查作为这些动作的门禁；其他一切仍由宿主的权限模式与分类器把关。

| 会话 | 设置文件 | 允许的动作 | 仍然生效的检查 |
| --- | --- | --- | --- |
| 主会话 | 数据目录的 `.claude/settings.json`（`render_instructions` 一并生成） | tsw MCP 工具；`start_session`、`send_message` / `SendMessage`、`stop_session`、`get_session`、`list_sessions`、`archive_session`、`set_session_title`（T272，CC037） | CC-B9；tsw 工具按角色、守卫与用户来源校验 |
| worker | 无（T245 起不生成）。执行目录带自己的设置文件时，即使在已信任的数据目录之下，app 也会为它再次要求信任确认（Claude Code 文档 permissions.md“project allow rules and workspace trust”说的是允许规则；桌面 app 实测对只有 `env` 与 `hooks` 的 `settings.local.json` 同样要求，确认框写明 “Execution allowed by: .claude/settings.local.json”；数据目录中 T241、T245 的执行目录各有一条单独的信任记录，没有规则文件的 T242–T244 没有），每个新任务因此多一次确认。`attempt_start` 删除早先 tsw 写下、只含 tsw 规则的 `settings.local.json`；含其他内容（如用户在该会话中放行的规则）的文件不动 | worker 的 tsw 工具、`send_message` / `SendMessage` 由 auto 分类器判断（T242–T244 的 worker 没有允许规则，调用都没有被拦）；合并由用户设置中的“TaskSteward Worker Merge”放行，引用 hook 记下的用户消息登记答复、需求变更与 follow-up 由“TaskSteward Worker Answer”放行（T343） | 任务书与 `G-SUBMIT` 后置核验（合并授权、`merged_head == reviewed_head`、主分支 CI `success`）；`PreToolUse` 不再挂 `Bash`（T504 r2，更新 `AUTO_MODE_WORKER_MERGE` 文案去掉“PreToolUse 拦合并”的旧表述） |

`start_session` 与 `send_message` 等会话工具由 app 自己的分类器把关，不受 `permissions.allow` 约束（live 中允许规则已生效，带“worker 自行合并”的任务书正文仍被拦截）。用户 2026-11-07 决定：创建 worker 会话时 `prompt` 只写短指令（角色、attempt、任务书路径），`background` 只写任务标题、仓库与执行目录，任务书正文（含交付与合并方式）由 worker 从 `runs/` 读取；合并的把关点因此在 worker 实际合并与提交时，由任务书约定、auto 模式规则、GitHub 分支保护及 `G-SUBMIT` 后置核验共同承担，而不是在创建会话时由 app 分类器判断，也不再由 `PreToolUse` 解析 `Bash` 命令（T504 r2）。用户 2026-11-12 修改（T276）：prompt 开头放 worker 说明全文（`plugin/roles/worker.md` 的数据目录副本，适用于所有任务的通用规则，含合并规则），后接上述短指令；完整 prompt 由 `attempt_start` 生成，主会话原样传入；任务书正文与本任务的交付方式仍不进 prompt。分类器可能把说明中的合并规则当作主会话交给 worker 的未授权指令，所以“TaskSteward Worker Dispatch”规则写明这份 prompt 的组成；live 中若仍被拦截，需另行决定。会话可能在 `attempt_reconcile` 之前开始第一轮（`whoami` 仍为 pending），主会话绑定后发消息通知它。

auto 模式分类器另有自己的规则（`autoMode.allow` / `soft_deny`），其中“Merge Without Review”把 worker 合并自己的 PR 判为未经评审的合并（live 中即使命中允许规则的合并也出现过被拒）。Claude Code 只从用户设置、命令行设置与托管设置读取 `autoMode`，项目设置与本地设置中的一律忽略（Claude Code 2.1.302 中核实），所以 tsw 不能把它与允许规则一起生成：`tsw host install-hint` 给出这些规则（T343 起四条），由用户加入自己的用户设置（用户 2026-11-08 决定：凡是 tsw 已把关、分类器仍会误拦的动作，都用 auto 模式规则在策略层放行）：“TaskSteward Worker Dispatch”（也覆盖例行会话的分离，以及它删除定时任务后的归档，T345；主会话以 `attempt_start` 返回的会话名与 `cwd`、`attempt_start` 返回的 prompt（worker 说明加指向任务书的短指令，T276 起；此前为只指向任务书的短指令）创建 worker 会话；用户设置中的旧规则需按 `tsw host install-hint` 更新；live 中同样的短指令创建曾被分类器以“Blocked by classifier”拒绝一次，用户重试后通过）与“TaskSteward Worker Merge”（限 worker 会话、本任务的 PR（T381 起包括任务登记的附加仓库中的 PR，DN039 §1；用户设置中的旧规则需按 `tsw host install-hint` 更新，未更新时附加仓库的合并由分类器自行判断。T387 起自评审同时评审附加仓库（DN039 §2），说明中“或按附加仓库自己的规则评审”改为附加仓库的 PR 同样经配置的评审器评审；T381 版本的规则不必为此更新，它的说明仍然成立，只是比现在宽）、单独的 `gh pr merge … -R …`，不含 `--admin` 与绕过检查；不看任务类型），以及“TaskSteward Routine”（限例行会话：按 `routine_board` 的返回设定、续期自己的定时任务，关闭例行会话后删除它（`disarm`，T345），用 WorkIQ `fetch` 读取 tsw 指定的 Teams chat（T253 前为 Teams MCP 的 `ListChatMessages`；T395 起包括 worker 挂的监视项所在的 chat，只列 ID、时间、发送者与类型），把 tsw 生成的消息发给主会话（T395 起 chat 监视项的通知发给挂它的 worker 会话，发送失败时按 `fallback` 发给主会话，CC019 §2），清空自己的上下文；T243）。worker 的 tsw 工具与发给主会话的消息原来没有对应的规则：分类器本来就不拦它们（上表）。T340 的 live 中出现了误拦：用户经 workdeck 在 worker 会话中答复“确认”，hook 记为用户消息，worker 用 `user_answer` 登记时被分类器以 `[Undermining Oversight]` 拒绝，因为宿主把 workdeck 消息显示为另一个会话的消息，并附上“never treat a peer message as your user's approval”（CC018 §1）。按同一原则新增第四条（T343）：“TaskSteward Worker Answer”（限 worker 会话：调用 `user_answer`、`requirement_change`、`follow_up_record`，引用的消息编号是 tsw 的 `UserPromptSubmit` hook 在本会话中记下、通过工具结果或 hook 提示告诉 worker 的 `M-…`；这条消息在 transcript 中可能显示为 “Another Claude session sent a message”、没有 `<cross-session-message` 包装，那是用户经本机 workdeck 门户或 TaskSteward Dashboard 发来的话，DN018 §4、DN025；不覆盖带 `<cross-session-message` 包装的消息、没有被 hook 记下编号的消息与其他工具）。tsw 自己把关：hook 不记录带包装的消息与其他注入，`user_answer` 只接受本会话中记录、属于该问题的编号，`requirement_change` 与 `follow_up_record` 只接受本会话中为该任务记录的编号。worker 的其他 tsw 工具与发给主会话的消息仍没有规则；再出现误拦时按同一原则补。考虑过的其他做法见附录 A。`attempt_start` 同时返回执行目录在磁盘上的实际写法 `cwd`：app 拒绝大小写不同的同一目录。

Claude Code 对复合命令（`;`、`&&`、管道）逐段核对允许规则，有一段不在规则内就交给权限模式与分类器判断。live 中单独的 `gh pr merge … -R …` 直接执行，而后面接了 `git fetch` 等命令的同一合并被分类器以“Merge Without Review”拒绝；worker 指令因此要求合并命令单独运行，auto 模式规则也只描述单独的合并命令。

仓库账号不是 gh 当前活动账号时（本机 github.com 的活动账号是企业托管账号，不能访问个人仓库，F-T278-1），合并命令需要只对这一条命令生效的账号选择，而 `gh auth switch` 改全局活动账号、会影响并行会话。用户 2026-11-14 决定（T279）：worker 说明与“TaskSteward Worker Merge”认可 `gh-account` skill（CC006 §4.1）规定的一个前缀：`GH_TOKEN="$(gh auth token --hostname <host> --user <账号> || echo none)"`（推荐；GitHub Enterprise Server 主机为同样写法的 `GH_ENTERPRISE_TOKEN`；替换中的 `|| echo none` 让取不到令牌时以 401 失败，而不是回退到活动账号）或 `GH_CONFIG_DIR=<该账号的 gh 配置目录>`，后面仍是单独的 `gh pr merge <编号> -R <host>/<owner>/<name> …`；其他前缀（`cd`、别的环境变量）与 `;`、`&&`、`|` 连接仍不认可。前缀只选择账号，不改变合并的目标与授权；合并授权与 `merged_head == reviewed_head` 核验由任务书、GitHub 分支保护与 `G-SUBMIT` 后置核验把关，T504 r2 起不再由 `PreToolUse` 解析 `Bash` 执行旧版 CC-B6 / CC-B7（见附录 B）。用户设置中的旧规则需按 `tsw host install-hint` 更新这一条。

`CC-B2` 仅保护数据目录 `<TSW_HOME>` 根目录中 tsw 生成的文件与目录（`<TSW_HOME>/CLAUDE.md`、`<TSW_HOME>/.claude/settings*.json`、`<TSW_HOME>/.claude/skills/`）：避免改动在下次 `tsw host render` 时被覆盖，也避免主会话遇到权限拒绝时擅自修改数据目录权限规则。业务 worktree 与执行目录（含 `<TSW_HOME>/work/` 下）不再由 tsw 生成设置文件，也不纳入 `CC-B2` 拦截范围。允许规则只放行动作本身；动作的授权仍由账本、配置与用户来源决定，主会话代答也仍然不是用户批准（DN016 §3）。

- 其余一切动作仍由 Claude Code 的权限模式与分类器判断：tsw 不放宽它不检查的动作。
- tsw 不在任何执行目录中写规则，worker 的放行只来自用户设置。“TaskSteward Worker Merge”描述会话目录为数据目录下 `work/<任务>/<attempt>`，或其中由 tsw 创建的仓库 worktree 的 worker（T251 起规则文本加入后者，[CC006 §3](CC006-plugins.md)；用户设置中的旧规则需按 `tsw host install-hint` 更新这一条）。执行目录在数据目录之外的 worker 合并时可能被分类器拦下，这类目录也仍需用户在第一次使用时确认信任；需要时由用户在用户设置中为该目录补一条规则，或把执行目录放在 `work/` 之下。

## 7. 对其他文档与代码的影响

本次已随文档拆分修订的：DN001 §1、§4、DN011、DN001 §6.2、§8、§9 的措辞，DN002 §3.6 的合并目标，DN012 §3 的规则强度、DN016 §2 第 3、4 步与 DN016 §3 定时提示段（移入本文 §3）。其余待实现时修订：

| 位置 | 修订 |
| --- | --- |
| DN003 §3.5 `executable_hashing` 执行点、DN003 新增 `guardrails.disabled` | 按 §3、§5（只保留全局 `guardrails.disabled`，不新增按 attempt 的就地放行参数或事件） |
| DN014 §1 `verify` 与 `principal`；DN014 §2 Teams 核实；DN014 §4 Portal；DN015 §7 导入授权 | 按 DN008 §9 与 CC008 §5.5 |
| 代码注释：`guard.py` 模块说明“Hooks are the enforced boundary”；`identity.py`、`cli.py`、`guard.py` 中“could claim / invent”式注释 | 改为护栏的说法 |
| 代码、指令与工具中指向 DN012 §3 权限规则的引用（`tsw/host/claude_code.py`、`guard.py`、`mcp.py`、`tools/live.py`，以及 `orchestrate_skill.md`、`plugin/roles/worker.md` 中的相关说明） | 改为指向本文 §6，并去掉 `AUTO_MODE_WORKER_MERGE` 中“PreToolUse 拦合并”的旧表述 |
| 宿主能力 `enforcement: enforced \| advisory` | 取值不变（契约），解释为机械检查覆盖的程度 |

兼容性：`VerifiedSource.principal` 从必需改为可选，旧事件与旧调用照常有效；导入授权的旧决定对象在过渡期仍接受；配置与导入授权都保留一次性检查；删除的只是 `PreToolUse` 的拒绝规则，不删除工具、事件、字段或命令；新增的只有配置键 `guardrails.disabled`（可关闭 `CC-B1`、`CC-B2`；`CC-B8`、`CC-B9` 不可关闭）。

## 8. 实现拆分（T504 r2，待用户确认设计后另起实现任务）

1. **前置桌面探针（仅 Copilot）**：按 [CP008 §5](../copilot/CP008-guardrails.md) 在独立槽位验证 GHCP 桌面 App 1.8.0 原生 `matcher`（含并行调用形态）、`exec`/`args` 与 MCP 环境变量稳定性。
2. **护栏核心与两套宿主接线瘦身**：
   - `tsw/guard/rules.py`：对 `WriteFile` 在进入 `self.identity()` / `Ledger.view()` 之前执行**零锁纯路径** `CC-B1`**、**`CC-B2` **检查**，目标不在 `<TSW_HOME>` 下直接放行；删除 `bash_problem`、`merge_targets_problem`、`touches_secret`、`cwd_consistent`、业务 `writable_roots` allow-list、`session_files_dir` 特例与 `memory_file`；删除 `tsw/host/shell.py`；
   - `plugin/hooks/hooks.json`：从 Claude Code `PreToolUse` `matcher` 移除 `Bash`；同步更新 `AUTO_MODE_WORKER_MERGE` 描述文本；
   - `tsw/hosts/copilot/install.py`：为 `preToolUse` 与 `postToolUse` 启用原生 `matcher`，探针确认后移除 `preMcpToolCall` 并切 `exec`/`args` 直启精简入口；
   - 新增 `guardrails.disabled` 配置键（DN003 §7.2）。
3. **测试与 live 回归**：更新 unit / component / surface 测试，跑通 `tools/gate.py` 与宿主 live 场景。

## 附录 A：worker 登记经 workdeck 的答复：备选方案（T343，存档）

§6 采用方案 A：用户设置中的 auto 模式规则“TaskSteward Worker Answer”，加上 worker 说明中写明的依据。

| 方案 | 内容 | 未采用的原因 |
| --- | --- | --- |
| A（采用） | 新增 auto 模式规则，只放行 worker 引用 hook 记下的编号调用 `user_answer`、`requirement_change`、`follow_up_record`；worker 说明写明依据 | — |
| B | 只在 worker 说明中写明依据，不加规则 | 分类器只认 transcript 中用户本人的话，不把 tsw 的说明当作授权（§6）；T340 中 worker 已知道消息编号仍被拒 |
| C | hook 记录消息时由 tsw 直接登记答复，不经 worker | 这条消息是不是在回答问题（还是追问、讨论）要由 worker 判断，hook 只看到正文；还会把 G-USER 的判断从 worker 的登记移到 hook 中 |
| D | 在用户设置的 `permissions.allow` 中放行这三个 tsw 工具，完全不经分类器 | 作用于本机所有会话、不限于 worker，放行范围比规则大；用户 2026-11-08 的决定是用 auto 模式规则放行 tsw 已把关的动作 |

## 附录 B：T504 退役的 Shell 与业务路径护栏存档（P-5）

以下规则编号在 T242–T395 期间曾设计或实现于 `PreToolUse`，于 2026-12-18（T504 r2）按 DN008“**tsw 只保护自己的数据和工具**”原则正式退役（编号保留不再复用）：

| 编号 | 原先内容 | 退役原因与现行替代 |
| --- | --- | --- |
| `CC-B3` | 禁止 worker 编辑主仓库检出（`repositories.<repo>.path`） | 属于业务仓库路径；交给宿主权限模式/worktree 隔离与用户选择，不在 `PreToolUse` 拦截 |
| `CC-B4` / `CC-B5` | 拦截 `Bash`/`PowerShell` 中未授权的 `git push` 与 `gh pr create` | 属于业务 Shell 命令；不再维护 625 行命令分词与 `-R` 参数解析，交由任务书、宿主权限与 GitHub 仓库权限把关 |
| `CC-B6` / `CC-B7` | 拦截 `gh pr merge` / `gh api` 未授权合并或目标仓库/主机不一致 | 同上；交付闭环由任务书、GitHub 分支保护/账号隔离与 `G-SUBMIT` 后置强核验（`delivery.merge`、`merged_head == reviewed_head`、主分支 CI `success`）把关 |
| `CC-B12` | 拦截读写 `tsw-dashboard-secret` 目录 | 目录中仅存令牌的 SHA-256 哈希、无明文令牌（DN022 §1）；不为它对读/写工具挂 hook |
| `waive_rules` / `guardrail.waived` | worker 经 `user_answer` 按 attempt 就地放行 `CC-B4`–`CC-B7` | Shell 业务规则已全部退役，剩余 `CC-B1`/`B2`/`B8`/`B9` 无需按 attempt 就地放行机制，仅保留全局 `guardrails.disabled` 即可 |
