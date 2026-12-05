# DN006 插件层：宿主集成、会话、人类渠道与数据存储

- 状态：设计草案（T233 r5，已按 PoC 结果修订；T243 增加 DN019 例行会话，重写 DN014 §3；T250 例行会话启动后从主会话名下分离；T251 DN015 §1 仓库任务的 worktree 在执行目录下；T256 DN016 §3 问题流程三步，DN014 §2 worker 提问不受 human_channels 控制、human_channels 决定主会话交给用户的方式与渠道命名，DN014 §3 Teams 卡片用富文本；T276 DN012 §2 worker 说明的单一来源与数据目录 roles/；T272 DN019 §5 默认例行项 session-scan；T279 DN012 §3 claude-code 生成的 skill 清单，DN016 §2 每一轮结束都 `wrap_up`；T282 DN015 §7 主会话自我更新：主会话可以运行 `host render`；T283 DN030 §1 按改动决定步骤的自我更新、DN030 §2 运行版本的记录、DN022 §1 Dashboard 常驻服务；T293 DN019 §6 读过正文、判定不转出的消息记在缓存中，之后不再读正文；T305 分发与安装移到 DN009：DN012 §2 宿主集成增加安装操作、DN018 §3 与 DN015 §7 安装脚本的会话例外、DN015 §1 安装脚本管理的检出、DN030 §1 `install` 与 `host_rules` 改为重跑安装；T309 DN018 §3 与会话链接的 `data-workdeck-session`；T332 DN018 §4 经 workdeck 发到会话的消息按用户本人的话处理，DN014 §1 `VerifiedSource.via`，DN015 §7 自我更新的确认；T334 DN018 §4 第 7 条运行中注入已在 Claude Code 上实测；T338 DN018 §4 一轮结束时从宿主记录读出 workdeck 来源：worker 会话的消息注明经由，workdeck 开始的一轮不提醒预启动；T343 DN018 §4 第 2 条以 hook 记录为准、宿主误拦按规则放行，第 4 条按开始这一轮的消息来源判断用户的 turn；T353 DN022 看板的页面布局：窄屏页头、计数卡一行且只留状态、筛选面板、任务流工具栏一行、随页面展开的任务流区域与拖拽平移；T355 DN023 添加到主屏幕：manifest、图标与访问权限；T357 DN025 在 Dashboard 中回答问题：答复作为用户的消息投递到 worker 会话，`ask_user` 的选项；T363 DN026 Dashboard 新建会话与备用会话的标签，修订为「备用 N」卡片与新建任务：请求交给主会话，DN014 §1 `via` 增加 dashboard；T375 DN026 新建任务的入口改为页头标题旁的「＋ 新建任务」（T370 方案 A，用户 2026-11-30 选定）；T367 DN031 终端一条命令的自我更新 `tsw host update`；T369 §4.1、DN013 §3 Codex 线程第一轮后可按名称找回，`codex-app-server` 承载 worker 的原型与 `codex-app`，DN012 §3 Codex 的 hooks，DN013 §5 宿主没有父子会话时的分组，§6.4、§9 B5 / B7 按实测修订，见 [CX001](codex/CX001-sessions-and-hosts.md)，用户 2026-11-29 确认；T372 DN013 §1、§2 一次性线程的归档 `oneshot_archive`，待用户确认；T378 DN018 §3 声明 `senders`；T376 DN024 Dashboard 的验收对话框：列出 open 的 follow-up，逐条选择转任务、驳回、暂不处理并附备注，验收后作为用户的一句话发给主会话；T380 DN026「＋ 新建任务」的小圆标包括进程停了而会话仍在的备用会话；T382 DN032 workdeck 拉起的 Dashboard 与插件条目随更新跟上，提议；T391 DN030 §1 原则 2 先预览再快进、原则 7 更新的时机，DN031 需要终端时主会话不先快进，用户 2026-12-02 选定方案 B；T397 DN017 主会话中以 `qq:` / `qq：` 开头的快速提问只在会话内回答，需要任务时先征得用户同意；T398 DN033 关闭宿主应用时由 Dashboard 常驻服务自动更新，提议；T395 DN020 worker 的 chat 监视项 `chat-watch`，DN019 §1–§3 转发可发给 worker 与 `fallback`；T404 §9 B1 按 Copilot app 阶段 0 实测改写，DN012 §3 与 DN013 §1、§3 的 Copilot 部分改为指向 `copilot/` 下的实现文档，DN049 宿主无关的核心改造，待用户确认；T415 DN018 §2 会话标签的 `short`：每种会话一个字母，供 workdeck 会话树显示为圆圈）
- 日期：2026-11-05
- 相关：[DN001 总体架构](DN001-architecture.md) · [DN002 任务状态机](DN002-task-state-machine.md) · [DN003 统一配置](DN003-unified-config.md) · [DN004 worker 自评审](DN004-worker-self-review.md) · [DN005 历史导入与 resume](DN005-history-import-and-resume.md) · [DN008 校验原则](DN008-guardrails.md) · [DN009 分发与安装](DN009-distribution-and-install.md) · 实现：[CC006 Claude Code 插件](claude-code/CC006-plugins.md)

## 1. 目标

用户 2026-11-05 提出的要求：

1. **不与 Claude 强绑定**：调度层插件化。没有 Claude Code 的用户可以用 Codex 或 GitHub Copilot 执行，没有 Codex 的用户可以换评审器；不同用户配置由不同的插件组合支持。
2. **主会话帮助响应 worker 的问题**：主会话自主判断能否自己处理，确需人类时，通过插件式渠道请求人类响应，例如发 Teams chat 后轮询回复，将来经 remote-hub web portal 响应。判断不按硬分类，由主会话在一定范围内自主决定。
3. **评审达到轮次上限后由主会话介入**：与 worker 提问走同一套判断流程，由主会话决定是否继续。
4. **评审器复用会话适配器**：评审单独配置用哪个会话适配器，可以与主会话、worker 不同。
5. **运行数据与产品 repo 分立**：用户 enlist 产品 repo，但不 check in ledger 和任务运行信息；运行数据放在指定的数据目录，备份该目录即可保证持久性。

本文确定插件类型、职责、接口和组合示例。核心逻辑（账本、状态机、守卫、评审协议、主会话判断规则、导入、渲染、经 tsw 工具的权限检查）不进入插件，所有宿主共用。

## 2. 插件类型一览

| 编号 | 插件类型 | 一句话作用 | 什么时候起作用 |
| --- | --- | --- | --- |
| P1 | 宿主集成（host integration） | 让某个宿主里的模型“知道流程、拿得到工具、越不过规则” | 安装与配置变更时生成文件；运行时由宿主自己执行 |
| P2 | 会话适配器（session） | 创建、续用、停止、观察会话；承载 worker，也承载一次性评审 | 派发、续用、评审时 |
| P3 | 人类渠道（human channel） | 把需要人类的请求送到人面前，并把核实过的答复取回 | 主会话决定交给人类时 |
| P4 | 存储后端（storage） | 数据目录的读写、加锁、备份 | 每次写账本或产物时 |

宿主相关的设计元素按上面四类插件归属；默认宿主 Claude Code 的对应关系见 [CC006 §1](claude-code/CC006-plugins.md)。

不变的部分：状态集合与迁移（DN002）、守卫语义、评审必经与提交周期（DN004）、导入规则（DN005）、事件格式。DN002 中只有 G-WINDOW 与预启动（attempt `standby`）依赖宿主能力：会话适配器声明 `dispatch_window=false` 时 G-WINDOW 永远满足，声明 `prestart=false` 时不做预启动。

## 3. 分层

![插件层架构](diagrams/plugin-architecture.svg)

图源：[diagrams/plugin-architecture.mmd](diagrams/plugin-architecture.mmd)

| 层 | 内容 | 是否随宿主变化 |
| --- | --- | --- |
| 核心 tsw core | 账本、状态机与守卫、评审协议、主会话判断规则、委托操作队列、导入、渲染、配置校验、经 tsw 工具的权限检查（`mcp-gate`）、插件加载 | 否 |
| 插件接口 | DN012–DN015 定义的 Protocol、能力声明、操作与回执格式 | 否（带版本号） |
| 插件实现 | Claude、Codex、Copilot、remote-hub、Teams 等具体实现 | 是 |
| 宿主中的模型会话 | 主会话、worker 会话、一次性评审会话 | 是 |

## 4. 两种执行方式：直接调用与委托操作

有些宿主的会话工具**只有该宿主中的模型能调用**（例如 Claude app 的 `start_session`、Copilot app 的 `create_session`、只在会话里可用的 Teams MCP 工具），tsw 进程无法直接调用。因此插件动作分两类：

| 方式 | 适用 | 流程 |
| --- | --- | --- |
| **direct** | 有可编程接口的宿主或渠道：Codex App Server（JSON-RPC）、`codex exec`、`claude -p`、远程会话中枢的 REST API、带独立凭据的 Graph 调用 | tsw 直接调用，结果写入账本 |
| **delegated** | 只有模型能调用的工具 | tsw 先落账一条待执行操作并交给主会话；主会话用宿主工具执行，再调用 `operation_receipt` 回填结果；tsw 校验后推进状态 |

这一模式沿用 orchestrator-agent 通知队列已验证的“claim → 主会话执行工具 → receipt”做法：产品只生成中性操作，主会话按当前宿主调用对应工具。

委托操作的示例（Claude app 宿主派发 worker）见 [CC006 §2](claude-code/CC006-plugins.md)。

约定：

- 操作先落账再交给模型执行；同一 `operation_id` 只执行一次，重复回执幂等。
- 结果未知时回执 `outcome: unknown`，tsw 按 `on_unknown` 对账（例如按会话名查找），绝不让模型盲目重试。
- 回执只记录工具真实返回的内容。主会话不能编造回执；tsw 能校验的字段（如会话名、消息 ID 格式）都会校验。

### 4.1 会话启动的两个阶段

多数宿主的“启动 worker”由两步组成：创建会话，再投递首条指令（brief）。两步分别落账、分别回执：

| 阶段 | 事件 | 完成证据 | 结果未知时 |
| --- | --- | --- | --- |
| 创建 | `attempt.session_created` | 会话引用（session / thread ID），且会话名或关联标记等于 `txxx-aN-gK` | 按会话名（或插件声明的关联标记）对账；找到则补记创建；确认没有则把本代次标为失效（DN002 §5.3），下一次派发用新代次 |
| 投递 brief | `attempt.brief_delivered` | 首条消息或首个 turn 被宿主接受的回执 | 重新投递同一 brief；brief 带 `operation_id`，worker 指令规定重复 brief 只确认不重做 |

T08（`attempt.bound`）要求两个阶段都有完成证据：**会话存在不等于启动完成**。

关联标记：承载 worker 的会话适配器**必须**声明一种“只凭代次就能找回会话”的方式（能力 `find_by_name` 或 `correlation_tag`），这是 `interactive` 能力的准入条件。Claude app 与 Copilot app 用会话名。Codex App Server 的线程名可以写入，但线程跑过第一轮之后才能按名称或目录列出（B7，T369 实测）：第一轮之前创建结果未知（例如取得线程 ID 后、登记之前进程退出）时不能按代次找回，所以 `codex-app-server` 还不满足这一条件，只是原型（[CX013 §1.2、CX001 §6 G5](codex/CX013-session-adapters.md)）。因此创建结果未知时总能对账，并按 DN002 的 T09 / attempt 阶段规则收口。

预启动（DN035）是同一个两阶段流程的提前执行：在用户 turn 中只完成“创建”（以待命说明启动会话），“投递 brief”推迟到派发时，可以在任何 turn 中进行。brief 在预启动时就按当前 revision 写出，需求变更时随之重写，派发时再按最新 revision 生成后投递（DN034 §1、DN035）：任务的决定落在任务书里，不依赖主会话的上下文。

会话适配器声明 `dispatch_window`（只有用户本人的 turn 能创建会话）时，宿主集成为预启动提供三项防错护栏（DN008），各宿主的做法见实现文档（Claude Code：[CC012 §2](claude-code/CC012-host-integration-and-hooks.md)、[CC008 §4](claude-code/CC008-guardrails.md)）：

1. **列出**：`attention` 的 `needs_prestart` 列出还没有会话的 `ready` 与等待依赖任务，不超过剩余的待命名额（DN035）；
2. **提醒**：宿主集成在一轮开始时记下这一轮是不是用户本人的 turn（注入的其他会话消息、app 事件、定时提示都不是），用户 turn 结束时 `needs_prestart` 非空就提醒一次；其他 turn 不提醒，因为那时不能创建会话；
3. **准备目录**：`attempt_start` 在请求创建会话前创建执行目录（预启动与派发都是），宿主创建会话时目录一定存在。

## 5. 公共约定

### 5.1 插件清单

```json
{
  "name": "tsw-claude",
  "plugin_api": 1,
  "provides": ["host_integration:claude-code", "session:claude-app", "session:claude-headless"],
  "requires": {"executables": ["claude"]},
  "config_schema": "schema/claude.schema.json",
  "entry": "tsw_plugins.claude:register"
}
```

一个插件包可以提供多种插件类型的实现。

### 5.2 通用规则

- **版本**：`plugin_api` 为整数，不兼容变更加 1；核心拒绝加载版本不匹配的插件。
- **能力声明**：每个实现都返回能力声明，核心据此选择流程，**不按宿主名分支**。
- **幂等**：所有写操作带 `operation_id` 或 `command_id`，重复调用不产生重复副作用。
- **错误码**：统一为 `UNAVAILABLE`（可重试）、`REJECTED`（明确拒绝）、`UNKNOWN`（结果不明，需对账）、`UNSUPPORTED`（能力不支持）、`AUTH`（凭据问题）、`QUIESCED`（数据目录静止中）。接口伪代码中的 `Result[...]` 在 Python 实现中表示为：成功直接返回值，失败抛出携带以上错误码的 `TswError`。
- **秘密**：插件只按名称引用凭据（系统凭据库或数据目录外的认证目录），不把秘密写入配置、账本或操作记录。
- **一致性测试**：每类插件都有一套基于假实现（fake）的一致性测试，覆盖幂等、结果未知对账和错误码；新插件必须通过对应的测试套件。

此处原有的内容已移到独立文档：[DN012 宿主集成（P1）](DN012-host-integration.md)、[DN013 会话适配器（P2）](DN013-session-adapters.md)、[DN016 用户输入与主会话判断](DN016-user-input-and-judgment.md)、[DN014 人类渠道（P3）](DN014-human-channels.md)、[DN019 例行会话](DN019-routine.md)、[DN020 worker 的 Teams chat 监视](DN020-teams-chat-watch.md)、[DN021 用户直接操作与终端命令](DN021-user-direct-operations.md)、[DN022 Dashboard 应用](DN022-dashboard.md)、[DN024 验收对话框](DN024-acceptance-dialog.md)、[DN025 在 Dashboard 中回答问题](DN025-answer-in-dashboard.md)、[DN026 在 Dashboard 中新建任务](DN026-new-task-in-dashboard.md)、[DN018 workdeck 集成](DN018-workdeck-integration.md)、[DN023 Dashboard 添加到主屏幕](DN023-dashboard-home-screen.md)、[DN036 follow-up](DN036-follow-up.md)、[DN027 任务流](DN027-task-flow.md)、[DN028 任务引用与检索卡片](DN028-task-references-and-cards.md)、[DN029 执行目录中的产出](DN029-outputs-in-work-dir.md)、[DN044 长期偏好](DN044-preferences.md)、[DN017 主会话中的快速提问 qq:](DN017-quick-questions.md)、[DN015 存储后端与数据目录（P4）](DN015-storage-and-data-directory.md)、[DN030 自我更新](DN030-self-update.md)、[DN031 终端一条命令更新：tsw host update](DN031-host-update-command.md)、[DN032 workdeck 拉起的 Dashboard 跟上更新](DN032-dashboard-follows-update.md)、[DN033 关闭宿主应用时自动更新](DN033-update-on-app-close.md)。

## 6. 组合示例

以下都是 `config/task-steward.json` 的**覆盖片段**，只列出与默认配置（DN003 §2）不同的部分，按 DN003 §5a 的规则合并：对象逐字段合并，数组整体替换，值为 `null` 表示删除该字段（例如不使用回退评审器）。

### 6.1 Claude Code + Codex（默认组合）

worker 在 Claude app，评审用 Codex：

```json
{
  "plugins": {"host_integration": "claude-code", "sessions": ["claude-app", "codex-app-server", "codex-exec"]},
  "roles": {
    "orchestrator": {"session": "claude-app"},
    "worker": {"session": "claude-app"},
    "reviewer": {"session": "codex-app-server", "fallback_session": "codex-exec", "model": "gpt-6-astra", "effort": "medium"}
  }
}
```

### 6.2 只有 Claude Code（没有 Codex）

评审改用同一宿主的 direct 形态（tsw 启动的 `claude -p`，CC004），并选与 worker 不同的模型：

```json
{
  "plugins": {"host_integration": "claude-code", "sessions": ["claude-app", "claude-headless"]},
  "roles": {
    "orchestrator": {"session": "claude-app"},
    "worker": {"session": "claude-app", "model": "claude-opus-5-5"},
    "reviewer": {"session": "claude-headless", "fallback_session": null, "model": "claude-sonnet-5-5", "effort": "high"}
  }
}
```

### 6.3 Claude Code + Copilot CLI 评审

评审用 Copilot CLI；模型写成 Copilot 允许的那一个（管理策略固定模型时必须一致，CP004 §4）：

```json
{
  "plugins": {"host_integration": "claude-code", "sessions": ["claude-app", "copilot-cli"]},
  "roles": {
    "reviewer": {"session": "copilot-cli", "fallback_session": null, "model": "gpt-6.1-sol", "effort": "medium"}
  }
}
```

### 6.4 只有 Codex（原型，T369）

`codex-app-server` 承载 worker 还只是原型（[CX013 §1.2](codex/CX013-session-adapters.md)），没有接入派发，这个组合目前不能通过配置校验。它展示的是正式实现后的形态；评审器也可以换成 Copilot CLI 的 Grok 或 MAI 模型（CX001 §3、§5）：

```json
{
  "plugins": {"host_integration": "codex", "sessions": ["codex-app-server", "codex-exec"], "human_channels": ["in-session"]},
  "input": {"channels": ["in-session"], "decision_digest": {"channel": "local"}},
  "roles": {
    "orchestrator": {"session": "codex-app-server", "model": "gpt-6-astra", "effort": "medium"},
    "worker": {"session": "codex-app-server", "model": "gpt-6-astra", "effort": "high", "permission_mode": "edits"},
    "reviewer": {"session": "codex-app-server", "fallback_session": "codex-exec", "model": "gpt-6-astra", "effort": "medium"}
  }
}
```

支持的前提：§4.1 的关联标记（线程第一轮之后按名称找回，第一轮之前以 `thread/start` 的同步返回值登记，T369 实测）与一个常驻承载线程的进程（CX013 §1.2）。届时它是 direct 方式，没有派发窗口限制，唤醒来自 tsw 监听 turn 完成事件。

### 6.5 GitHub Copilot app + remote-hub Portal

```json
{
  "plugins": {"host_integration": "copilot", "sessions": ["copilot-app", "codex-exec"], "human_channels": ["in-session", "hub-portal"]},
  "input": {"channels": ["in-session", "hub-portal"], "decision_digest": {"channel": "hub-portal"}},
  "roles": {
    "orchestrator": {"session": "copilot-app"},
    "worker": {"session": "copilot-app", "permission_mode": "edits"},
    "reviewer": {"session": "codex-exec", "fallback_session": null, "model": "gpt-6-astra", "effort": "medium"}
  }
}
```

### 6.6 Claude 主会话 + remote-hub worker

worker 用 direct 的 remote-hub 会话，主会话可以在任何宿主：

```json
{
  "plugins": {"host_integration": "claude-code", "sessions": ["claude-app", "remote-hub", "codex-app-server"], "human_channels": ["in-session", "hub-portal"]},
  "input": {"channels": ["in-session", "hub-portal"], "decision_digest": {"channel": "hub-portal"}},
  "roles": {
    "orchestrator": {"session": "claude-app"},
    "worker": {"session": "remote-hub"},
    "reviewer": {"session": "codex-app-server", "fallback_session": null, "model": "gpt-6-astra", "effort": "medium"}
  }
}
```

## 7. 能力缺失的影响

| 能力缺失 | 影响 | 设计中的处理 |
| --- | --- | --- |
| worker 会话无 `user_direct_chat` | 用户不能在 worker 会话直接回答 | worker 层的会话内提问不可用；问题交主会话，按 `plugins.human_channels` 投递，答复由主会话登记 |
| `wake=poll` 或 `none` | worker 提交后主会话不能被即时唤醒 | 主会话在每个用户 turn 和定时唤醒时读取 inbox；Dashboard 页面显示“待主会话处理” |
| `dispatch_window=true` | 自动 turn 中不能在任务目录创建会话 | DN002 G-WINDOW 与预启动（DN035）生效：在用户 turn 中预启动，之后任何 turn 都可投递任务书 |
| P1 规则为 `advisory` | 写入范围等规则只是提示 | G-ACCEPT 增加范围核对；报告标注提示级 |
| 没有满足 oneshot + direct + 只读的会话适配器 | 无法评审，不能满足 G-SUBMIT | 配置校验失败，不能派发；用户也可以关闭自评审（DN004 §9） |

## 8. 对其他文档的影响

- DN001：控制根改称数据目录（DN015），产品 repo 与数据分离；工具表增加 `operation_receipt`、`input_triage`、`input_response`。
- DN002：T11 / T12 的触发与主会话判断（DN016）；评审预算用完与阻断项延后由主会话决定（E04、G-SUBMIT）；G-WINDOW 与预启动依赖会话适配器能力（PoC 后修订：取消 worker 的提案卡片路径）。
- DN003：`plugins`（`host_integration`、`sessions`、`human_channels`、`storage`）、`roles.*.session`、`input`、`review.orchestrator_extension_limit`、`policies.reserved_for_user`。
- DN004：评审器经 `roles.reviewer.session` 选用会话适配器；预算用完与延后请求交主会话判断。
- DN005：导入目标为数据目录；旧控制仓库中的只读 runs 复制到数据目录 `legacy/` 下。

## 9. 待验证假设

| 编号 | 假设 | 不成立时 |
| --- | --- | --- |
| B1 | Copilot app 的 `create_session` 能在已有目录启动，并支持 interactive 模式与跨会话消息唤醒 | **T404 阶段 0 实测**（Copilot app 1.5.0）：不能指定目录（`create_session` 没有目录参数）；interactive、跨会话消息与 idle 通知唤醒成立，非用户 turn 中也能建会话。采用“由 app 创建 worktree，再由 tsw 接管登记”（方案 B）：主会话 `add_repository` 登记仓库项目，`create_session` 的 `workspace_type: "worktree"` 由 App 建 worktree，tsw 按 `get_session` 的路径与分支登记；归档会话删除该 worktree，所以合并或推送之后才归档（[DN049 §3.2](DN049-host-neutral-core.md)、[CP010 §2](copilot/CP010-sessions.md)、[CP001 §3](copilot/CP001-sessions-and-hooks.md)） |
| B2 | Copilot CLI 可以只读、非交互地运行并返回最终消息 | **T325 实测成立**：`copilot -p --output-format json`，`--available-tools` 加 `--deny-tool` 只读，`--session-id` / `--resume` 续用（[CP004 §2](copilot/CP004-reviewer.md)） |
| B3 | Teams 工具能读取自聊中卡片之后的新消息，并给出回复所引用的消息 ID | 只按正文中的请求 ID 对应（DN014 §3 第 3 步的另一条件照常生效）；T243 live 验证 |
| B4 | Hub 门户能调用 tsw 的本机端点，或由 tsw 主动拉取答复 | tsw 定时拉取 Portal 答复（poll） |
| B5 | Codex App Server 的 `workspace-write` 可写根足以作为 worker 写入边界 | 降级为 advisory，并在 G-ACCEPT 核对。**T369 实测**：本机 Windows 上 `workspace-write` 线程的 shell 命令全部因沙箱初始化失败而失败（CX001 §6 G1），尚不能承载要运行命令的 worker |
| B6 | 宿主会话内的定时唤醒可以承载例行会话（Claude Code 的验证项见 CC019 §4） | 例行会话的规则只在主会话运行 `sync` 或给例行会话发消息时执行 |
| B7 | Codex App Server 创建线程时可写入可检索的标题或元数据 | **T369 实测成立（第一轮之后）**：codex-cli 0.163.0 中，线程跑完第一轮后 `thread/list` 按 `searchTerm`（名称）与 `cwd` 都能立即找到；第一轮之前列不出（PoC 时的现象）。tsw 以 `thread/start` 的同步返回值登记线程 ID（[CX013 §1.2](codex/CX013-session-adapters.md)） |
| B8 | `claude -p` 能只读、非交互地运行，并可用 `--resume` 续用 | **T331 实测成立**：清除继承的宿主环境变量、`--tools` 只读工具、`dontAsk`、`--safe-mode` 不加载插件与 hooks、显式模型，`--session-id` / `--resume` 续用（[CC004 §2](claude-code/CC004-reviewer.md)）。T325 曾改用子代理（`claude-subagent`），T331 删除 |

## 附录 A：备选方案存档

各项已随所属章节移到：[DN022](DN022-dashboard.md)、[DN027](DN027-task-flow.md)、[DN019](DN019-routine.md)、[DN024](DN024-acceptance-dialog.md)、[DN025](DN025-answer-in-dashboard.md)、[DN029](DN029-outputs-in-work-dir.md)、[DN032](DN032-dashboard-follows-update.md)。
