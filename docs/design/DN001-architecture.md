# DN001 总体架构：TaskSteward 任务编排器（默认宿主 Claude Code）

- 状态：设计草案（T233 r5，已按 PoC 结果修订；T395 DN011 worker 工具 `chat_watch_add` / `chat_watch_remove`）
- 日期：2026-11-05
- 相关：[DN002 任务状态机](DN002-task-state-machine.md) · [DN003 统一配置](DN003-unified-config.md) · [DN004 worker 自评审](DN004-worker-self-review.md) · [DN005 历史导入与 resume](DN005-history-import-and-resume.md) · [DN006 插件层](DN006-plugin-layer.md) · [DN007 账本与上下文检索](DN007-ledger-and-context.md) · [DN008 校验原则](DN008-guardrails.md) · 实现：[CC001 Claude Code 上的会话与 hooks](claude-code/CC001-sessions-and-hooks.md)

## 1. 背景

上一代实现 **orchestrator-agent** 由 Codex 或 Copilot 主会话按 skill 约定调度，Python 账本只记账和设门禁，不调用模型。约定大量写在 `AGENTS.md` 和 skill 里，执行靠模型自觉；平台差异分散在两份平台参考里。

本设计保留它的领域模型（仓库配置、研究 / 设计 / 开发三类任务、worktree、集成、PR 与产出登记、用户验收、归档），并做三点改变：

- 状态推进由程序门禁、事件驱动和幂等命令保证，不依赖模型自觉；
- 会话管理交给宿主自身的会话能力，防错规则交给宿主上的确定性护栏（DN008）；
- 宿主相关的部分经插件层接入（DN006），默认宿主是 Claude Code 桌面 app。

## 2. 目标与非目标

**目标**

1. 主会话（orchestrator）是 Claude Code app 中的一个会话；每个任务的 worker 是它启动的**关联子会话**（sub session），用户可在侧栏直接与 worker 对话。
2. worker 完成任务后，自己调用 Codex（`gpt-6-astra`，推理强度 `medium`，只读沙箱）评审成果，并自行决定是否迭代；之后由主会话验收，最后交用户人工验收。
3. 所有参数（各角色模型、effort、权限模式、评审器、并发、仓库、通知、策略）放在**一个统一配置**中，见 DN003。
4. 可以导入 orchestrator-agent 的全部历史。pending 与待用户验收的任务可凭任务书和已有交付报告 resume；已归档、已验收的任务只读，见 DN005。
5. 状态由账本事件驱动，任务状态机见 DN002。
6. 调度层插件化，支持不同用户配置（例如没有 Codex 或没有 Claude Code），见 DN006。
7. 任务内需要用户决定的事（提问、评审预算用完、阻断项延后请求）由 worker 在自己的会话里直接问用户，超时无人回复才转交主会话；跨任务的事由主会话在授权边界内综合判断，确需人类时经插件式渠道请求（in-session、Teams、remote-hub Portal），见 DN016。
8. 运行数据放在与产品 repo 分离的数据目录，备份该目录即可，见 §6 与 DN015。

**非目标**

- 不为某个宿主写专用核心逻辑；宿主差异只出现在 DN006 的插件实现中。
- 不提供“Astra 对照版”（面向用户成品由另一模型独立出一版再比较）。该功能删除，导入的历史对照目录只作证据保留。
- 不默认对可执行文件做哈希，也不在设计中引入可执行文件哈希校验（用户 2026-10-30 全局约定）。
- 本文是产品设计，不授权实现运行代码；实现另立开发任务。

## 3. 术语

| 术语 | 含义 |
| --- | --- |
| 数据目录（`TSW_HOME`，原称控制根） | 存放用户配置、TODO、任务书、账本、runs 的目录，与产品 repo 分离；主会话的 cwd（DN015） |
| 产品仓库 | 本仓库 `task-steward`：插件、tsw core、MCP server、hooks、文档 |
| tsw | TaskSteward 的核心库与 CLI（Python 3.10+ 标准库） |
| 主会话 / orchestrator | 在数据目录打开的 Claude app 会话，持有调度租约 |
| worker 子会话 | 主会话经会话适配器启动的关联会话，一个 attempt 一个 |
| attempt | 一次执行尝试 `Txxx-aN`，绑定一个子会话和一个执行目录 |
| 执行目录 | 设计 / 开发任务的独立 worktree，或研究任务的工作目录 `work/Txxx/aN/`；设计 / 开发任务另以 `work/Txxx/aN/` 作为草稿可写根（DN015 §4） |
| reportable 事件 | 需要主会话处理的事件：提交、提问、评审受阻、明确停止、`[report]` 回传 |

## 4. 总体架构

![总体架构](diagrams/architecture.svg)

图源：[diagrams/architecture.mmd](diagrams/architecture.mmd)

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| 主会话 | Claude app，cwd = 数据目录 | 理解需求、规划依赖、派发、核验、验收、与用户沟通；所有状态变更都经 tsw 工具 |
| worker 子会话 | Claude app，cwd = 执行目录 | 调查、实现、验证、写报告、调用 Codex 自评审并决定迭代、提交 |
| tsw MCP server | 插件提供，stdio | 按会话角色暴露工具（DN011），所有写操作都经它进入账本 |
| hooks | 插件提供 | 角色识别、防错护栏（DN008）、主会话结束前的待办检查（DN011 §3） |
| skills | `tsw-orchestrate`：宿主集成生成在数据目录的 `.claude/skills/`；其余由插件提供 | `tsw-orchestrate`（主会话流程，只有在数据目录打开的会话加载）、`worker`（执行协议）、`self-review`（评审处置规范） |
| tsw core | 产品仓库 Python 包 | 账本、配置、门禁、渲染、导入、插件加载（评审器等插件见 DN006） |
| 事件账本 | 数据目录 `ledger/` | 唯一事实来源，JSONL 追加写，带序号和前序摘要链 |
| 投影与检索索引 | 数据目录 `cache/state.sqlite`、`cache/context.sqlite` | 可随时由账本重建的状态投影与任务卡片 / 全文索引（DN007） |
| 渲染器 | tsw core | 每次事件提交后生成 STATUS.html / ARCHIVE.html，模型不写页面；用户启动的 Dashboard 应用（`tsw status serve`）按请求生成同一页面并加上验收、退回、取消按钮（DN022） |
| Codex reviewer | 本机 `codex` CLI | worker 调用的一次性只读评审线程 |

## 5. 角色与职责

| 事项 | 用户 | 主会话 | worker 子会话 | Codex reviewer |
| --- | --- | --- | --- | --- |
| 提出 / 修改需求 | 负责 | 记录任务书与 revision | 只在 `[report]` 时回传用户新要求 | — |
| 规划、依赖、并发 | 可指定约束 | 负责 | — | — |
| 准备执行目录、派发 | — | 负责 | — | — |
| 实现与验证 | 可在子会话直接指导 | 不代做 | 负责 | — |
| 成果评审 | — | 复核评审证据 | 发起、逐条处置、决定迭代 | 给出结构化意见 |
| 开 PR 与合并 | 授权（`delivery.merge`，按仓库）；确认须用户确认的改动 | 未授权时合并；授权时核对 worker 附的合并与 CI 证据 | 授权时自行开 PR、合并，等主分支上合并提交的 CI 通过（必要时跑合并后的 live）再提交（DN002 §3.6） | — |
| 技术验收（done） | — | 负责，逐项核验 | 提供证据 | — |
| 人工验收（accepted） | 负责 | 记录真实来源 | — | — |
| 归档 | 可指定 | 执行并核实会话处置 | — | — |

此处原有的内容已移到独立文档：[DN010 会话模型与调度租约](DN010-session-model.md)、[DN011 角色与工具面](DN011-roles-and-tools.md)。

## 6. 数据与存储

存储分层（事件账本 / 投影 / 检索索引）、读写路径、检查点与重建，以及主会话如何检索历史任务信息，见 [DN007](DN007-ledger-and-context.md)。

### 6.1 数据目录布局

运行数据全部放在数据目录（`TSW_HOME`），不提交到产品 repo；产品 repo 只有代码、插件、schema、模板和文档。数据目录的定位、备份与恢复见 DN015。下文出现的“控制根”均指数据目录。

```text
<TSW_HOME>/
  tsw-home.json                  数据目录版本与产品兼容版本
  CLAUDE.md / AGENTS.md          主会话常驻规则（由宿主集成 P1 生成，精简；流程在 skill）
  .claude/skills/tsw-orchestrate/ 主会话 skill（由宿主集成 P1 生成）
  config/task-steward.json        统一配置（DN003）
  config/prompts/                用户覆盖的角色指令、评审模板（可选）
  roles/worker.md                worker 说明，worker 会话提示语的开头（tsw host render 生成，DN012 §2）
  todo/TODO.md, todo/Txxx.md     任务索引与任务书（用户意图）
  ledger/events/YYYY-MM-<首个序号>.jsonl  活动分段；封存后为 .jsonl.gz，原字节不改
  ledger/imported/orchestrator-agent/   导入的原始事件卷与 manifest（DN005）
  runs/Txxx/aN/                  brief、报告（md + html）、评审证据、验收记录
  outbox/                        通知与人类渠道请求的持久队列
  legacy/                        导入的旧系统只读成果（DN005）
  work/                          worker 草稿与研究缓存（不直接写 runs/）
  views/STATUS.html, ARCHIVE.html  生成视图
  cache/                         投影 state.sqlite、会话登记等可重建缓存（备份可排除）
  locks/                         调度租约与写锁（备份排除）
```

### 6.2 事件格式

```json
{
  "schema": 1,
  "sequence": 1024,
  "time": "2026-11-05T02:41:00Z",
  "type": "worker.submitted",
  "task_id": "T241",
  "revision": 2,
  "attempt": "a1",
  "actor": {"role": "worker", "session_id": "local_…"},
  "command_id": "T241-a1-submit-3",
  "data": {"head": "4f1c…", "report": "runs/T241/a1/result.html", "reviews": ["r1", "r2"]},
  "prev": "<前一条事件规范 JSON 的 SHA-256>",
  "checksum": "<本条事件规范 JSON 的 SHA-256>"
}
```

- 每行是事件的规范 JSON（键排序、无空白、UTF-8）；`checksum` 是去掉 `checksum` 字段后的规范 JSON 的 SHA-256，`prev` 是前一条的 `checksum`（第一条为 64 个 0）。摘要链只覆盖账本 JSON 文本，用于检测截断、损坏与意外修改，不涉及可执行文件。
- 带 `command_id` 的事件同时记录可选字段 `command_digest`（命令输入规范 JSON 的 SHA-256），使投影重建后仍能识别“同一 `command_id`、内容不同”的重复提交并拒绝。
- 分段按月或按 16 MiB 封存；同一个月可能有多个分段，文件名带分段中第一个事件的序号。
- 投影损坏时用 `tsw ledger rebuild` 流式重放。
- 日常命令只读投影和活动分段。

### 6.3 runs 目录

```text
runs/Txxx/aN/
  brief.md / brief.json          任务书快照（revision、执行目录、可写路径、依赖成果）
  result.md / result.html        worker 交付报告（在 work/ 起草，submit 时由 tsw 导入；html 由 tsw render 生成）
  review/rK-request.md           第 K 轮评审包
  review/rK.json                 Codex 结构化意见
  review/rK-decision.json        worker 逐条处置与 iterate / finalize / escalate 决定
  review.md / review.html        主会话技术验收结论（逐项）
  user-acceptance.json           用户验收来源（会话、消息引用、原话、revision）
```

## 7. 端到端流程

![端到端时序](diagrams/end-to-end-sequence.svg)

图源：[diagrams/end-to-end-sequence.mmd](diagrams/end-to-end-sequence.mmd)

## 8. 与 orchestrator-agent 的对比

| 方面 | orchestrator-agent | 本设计 |
| --- | --- | --- |
| 编排者 | Codex / Copilot 主会话 + Python 账本 | 宿主中的主会话 + tsw 程序门禁 |
| worker | 原生子代理或独立会话（4 种通道） | 会话适配器承载的关联子会话（默认 Claude app） |
| 工具调用 | shell 调 `python -m orchestrator` | 按角色的 MCP 工具，身份由 cwd + hook 校验 |
| 规则执行 | 主要靠 AGENTS.md / skill 文本 | 程序门禁 + 宿主上的确定性护栏 + 精简 skill |
| 唤醒 | 平台通知、inbox 监听 | 仅 reportable 事件（worker 向持租主会话发消息 + 兜底事件） |
| 评审 | 主控 / worker 选用 Astra reviewer；另有 Astra 对照版 | worker 调用配置指定的只读评审器（默认 Codex Astra），自主迭代；无对照版 |
| 状态存储 | JSONL 事件 + 检查点 | JSONL 事件 + 可重建 SQLite 投影与检索索引 |
| 并发 | `max_workers` | `scheduling.max_workers` 门禁 |

## 9. 关键决策

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D1 | worker 使用 app 关联子会话，不用 Agent 子代理 | 用户可直接对话；生命周期独立，可停、可续、可交接；每个任务专属 |
| D2 | JSONL 事件为唯一事实，SQLite 只作投影 | 便于 Git 同步和审计，可与导入的历史卷并存；投影可丢弃 |
| D3 | 工具面采用 MCP，角色按宿主提供的会话 ID 解析 | 去掉 prompt 中的 token 和 shell 审批开销；参数有类型；按角色隔离 |
| D4 | 可机械检查的防错规则由 hooks 作为护栏执行（DN008） | 减少常驻规则文本，避免模型遗忘；护栏只拦已知的错误动作，其余交给宿主 |
| D5 | worktree 由 tsw 创建，子会话以 `cwd` + `use_worktree:false` 打开 | 保留证据目录；app 归档会话不删除执行现场 |
| D6 | 删除 Astra 对照版，新增 worker 自评审 | 用户 2026-11-05 指定；评审意见由执行者处置，减少主控往返 |
| D7 | 只处理 reportable 事件 | 沿用用户 2026-10-13 的协调约定，控制 token 成本 |
| D8 | 统一配置单文件，本机 overlay 只允许路径类字段 | 所有参数一处可见；机器相关路径不进入共享配置 |
| D9 | 产品 repo 与数据目录分离；数据目录可选作为用户自己的私有 Git 仓库 | 多用户共用同一产品 repo 而不交叉提交运行信息；备份数据目录即可持久化 |
| D10 | 历史以“原卷字节保存 + 每任务导入事件”方式导入 | 历史可审计、不改写；只读与可 resume 分类明确 |
| D11 | 宿主相关能力经插件层接入，宿主工具只能由模型调用时用“委托操作 + 回执” | 不与单一宿主绑定；沿用旧系统通知队列已验证的 claim/receipt 模式 |
| D12 | worker 提问、评审预算用完、延后请求先由主会话在授权边界内综合判断，确需人类再经渠道请求 | 减少打断用户；判断不按硬分类，唯一硬边界是不越过已有授权；决定留痕并汇总给用户核对 |
| D13 | 评审器复用会话适配器的 oneshot 能力，由 `roles.reviewer.session` 单独选择 | 插件类型更少；评审可以与主会话、worker 使用不同宿主 |
| D14 | 历史检索以任务卡片为单位分层读取，用户决定与偏好结构化积累 | 主会话在上下文预算内找到依据；替代把用户约定写成常驻长文本 |

## 10. 平台假设的 PoC 结果

默认宿主 Claude Code app 的平台假设与 2026-11-05 的 PoC 结果见 [CC001 §2](claude-code/CC001-sessions-and-hooks.md)。

## 11. 文档索引

| 文档 | 内容 |
| --- | --- |
| [DN001 总体架构](DN001-architecture.md) | 本文 |
| [DN002 任务状态机](DN002-task-state-machine.md) | 按主控视角划分状态的单张状态机（含 worker 内部评审子状态）与导入映射；完整迁移表、守卫条件、attempt 阶段、事件类型、不变量、异常恢复 |
| [DN003 统一配置](DN003-unified-config.md) | `config/task-steward.json` 结构、字段、校验与生效规则 |
| [DN004 worker 自评审](DN004-worker-self-review.md) | 评审流程、评审器调用（实现见 CX004、CC004、CP004）、可关闭的自评审、输出契约、处置规范、迭代决策、主控复核 |
| [DN005 历史导入与 resume](DN005-history-import-and-resume.md) | 导入来源、分类规则、导入步骤、验证与回退 |
| [DN006 插件层](DN006-plugin-layer.md) | 四类插件（宿主集成、会话适配器、人类渠道、存储后端）的分层、执行方式与公共约定；组合示例；能力缺失的影响 |
| [DN007 账本与上下文检索](DN007-ledger-and-context.md) | 三层存储、写读路径与重建；L1 投影 |
| [DN008 校验原则](DN008-guardrails.md) | 安全边界与信任假设；护栏只防诚实 agent 出错：确定性死规则、易用性优先、block list、escape；保留 / 简化 / 删除标准 |
| [DN009 分发与安装](DN009-distribution-and-install.md) | 两条各自在一处完成的安装路径（终端、宿主会话）、共用的安装脚本 `tsw setup`、安装后单一来源、用户设置与会话例外 |
| [DN010 会话模型与调度租约](DN010-session-model.md) | 主会话与 worker 子会话、平台约束与派发策略、调度租约、用户直接与 worker 对话、子代理的使用边界 |
| [DN011 角色与工具面](DN011-roles-and-tools.md) | 角色解析、按角色的 MCP 工具、宿主集成的检查点 |
| [DN012 宿主集成（P1）](DN012-host-integration.md) | 宿主集成插件（P1）解决的问题、接口与实现 |
| [DN013 会话适配器（P2）](DN013-session-adapters.md) | 会话适配器插件（P2）的职责、能力、接口与实现；三个角色的选用；没有父子会话时的分组 |
| [DN014 人类渠道（P3）](DN014-human-channels.md) | 人类渠道插件（P3）的接口与实现、Teams 答复的回收与登记、Hub Portal |
| [DN015 存储后端与数据目录（P4）](DN015-storage-and-data-directory.md) | 存储后端插件（P4）；产品 repo 与数据目录分离、数据目录布局、写入边界、备份与恢复、单写者 |
| [DN016 用户输入与主会话判断](DN016-user-input-and-judgment.md) | 两类事项（先问用户、跨任务的交主会话）、在 worker 会话中直接问用户、超时转交、迟到的答复、主会话的判断与决定记录 |
| [DN017 主会话中的快速提问 qq:](DN017-quick-questions.md) | 以 `qq:` 开头的快速提问在主会话中就地回答，不登记任务 |
| [DN018 workdeck 集成](DN018-workdeck-integration.md) | 会话链接、会话标签端点、workdeck 插件 manifest、经 workdeck 发到会话的消息 |
| [DN019 例行会话](DN019-routine.md) | 例行会话的职责、例行表、每次运行、默认与 Teams 例行项、启动与参数 |
| [DN020 worker 的 Teams chat 监视](DN020-teams-chat-watch.md) | worker 在例行表中挂监视项，等 Teams chat 中的回复 |
| [DN021 用户直接操作与终端命令](DN021-user-direct-operations.md) | 用户不经主会话直接验收、退回或取消任务：终端命令与可信来源 |
| [DN022 Dashboard 应用](DN022-dashboard.md) | Dashboard 应用：常驻服务、按钮、任务书、单任务视图、路径与代理、视图与页面布局、自动刷新 |
| [DN023 Dashboard 添加到主屏幕](DN023-dashboard-home-screen.md) | 把 Dashboard 安装为主屏幕应用（PWA） |
| [DN024 验收对话框](DN024-acceptance-dialog.md) | Dashboard 中的验收对话框 |
| [DN025 在 Dashboard 中回答问题](DN025-answer-in-dashboard.md) | 在 Dashboard 中回答问题 |
| [DN026 在 Dashboard 中新建任务](DN026-new-task-in-dashboard.md) | 在 Dashboard 中新建任务 |
| [DN027 任务流](DN027-task-flow.md) | 任务流：任务与依赖的节点图、布局与时间口径 |
| [DN028 任务引用与检索卡片](DN028-task-references-and-cards.md) | 任务引用与检索卡片 |
| [DN029 执行目录中的产出](DN029-outputs-in-work-dir.md) | 执行目录中的产出：登记、链接与显示 |
| [DN030 自我更新](DN030-self-update.md) | 自我更新：按改动决定步骤、运行版本的记录 |
| [DN031 终端一条命令更新：tsw host update](DN031-host-update-command.md) | 终端一条命令更新：`tsw host update` |
| [DN032 workdeck 拉起的 Dashboard 跟上更新](DN032-dashboard-follows-update.md) | workdeck 拉起的 Dashboard 跟上更新 |
| [DN033 关闭宿主应用时自动更新](DN033-update-on-app-close.md) | 关闭宿主应用时自动更新 |
| [DN034 需求变更](DN034-requirement-change.md) | 需求变更，与 worker 登记会话中的需求变更 |
| [DN035 预启动](DN035-pre-start.md) | 为已规划的任务预启动 worker 会话 |
| [DN036 follow-up](DN036-follow-up.md) | follow-up：任务之后要做的事，与卡片上的显示 |
| [DN037 worker 会话的标题与归档](DN037-worker-session-titles.md) | worker 会话的标题与归档 |
| [DN038 备用会话池](DN038-spare-session-pool.md) | 备用会话池 |
| [DN039 一个任务的多个仓库](DN039-multiple-repositories.md) | 一个任务的多个仓库，与多仓库任务的评审 |
| [DN040 每个仓库的 code 任务上限](DN040-repo-code-task-cap.md) | 每个仓库同时运行的 code 任务上限 |
| [DN041 评审模型的选择](DN041-reviewer-models.md) | 评审模型的选择 |
| [DN042 评审线程的归档](DN042-reviewer-thread-archive.md) | 评审线程的归档 |
| [DN043 任务上下文检索](DN043-context-retrieval.md) | 主会话需要的历史、L2 检索索引、主会话与 worker 的读取方式、导入历史的索引 |
| [DN044 长期偏好](DN044-preferences.md) | 用户决定与长期偏好、长期偏好页 |
| [DN045 任务结束时搜集偏好候选](DN045-preference-candidates.md) | 任务结束时搜集偏好候选 |
| [DN046 resume](DN046-resume.md) | resume 资料包、各状态的 resume 方式 |
| [DN047 安装之后：第一个主会话与示例任务](DN047-first-session-and-example-task.md) | 安装之后：第一个主会话与示例任务 |
| [DN048 终端入口的交互](DN048-terminal-interaction.md) | 终端入口的交互：交互规范、启用与回退、安装进度 |
| [DN049 宿主无关的核心](DN049-host-neutral-core.md) | 接入第二个宿主之前的核心改造：接口进代码、宿主建的 worktree 的接管、按调用取身份、护栏与宿主解析分离、按宿主渲染、测试按宿主拆分；第 2 步与第 3 步的分界 |
| [DN050 GitHub issue 定时查看](DN050-github-issue-scan.md) | 例行会话定时查看仓库新开的 GitHub issue、转主会话判断、乐观锁认领（`issue_claim`）、处置记账（`issue_handle`）与任务书条件注入 |
| [DN051 按模型系列确定性注入信任边界与反过度防御指引](DN051-model-guidance.md) | 任务级 `worker` 覆盖、attempt 启动模型冻结与按模型系列向任务书/评审请求注入信任边界及反过度防御指引 |

宿主相关的实现放在 `docs/design/<宿主>/` 下，编号与所实现的 DN 相同：

| 文档 | 内容 |
| --- | --- |
| [CC001 Claude Code 上的会话与 hooks](claude-code/CC001-sessions-and-hooks.md) | DN001 在 Claude Code 上的范围与平台假设的 PoC 结果 |
| [CC004 Claude Code 评审器](claude-code/CC004-reviewer.md) | `claude-headless`：tsw 启动的 `claude -p` 一次性只读评审 |
| [CC006 Claude Code 插件](claude-code/CC006-plugins.md) | 插件范围、委托操作示例、会话能用到的 skill / MCP / worktree、`gh-account` 与 `task-intake` skill |
| [CC008 Claude Code 上的护栏](claude-code/CC008-guardrails.md) | 分工、block list 规则与 escape、现有校验逐项归类、允许规则 |
| [CC009 Claude Code 上的安装](claude-code/CC009-install.md) | 一步安装插件、改指本机检出、`/task-steward:setup`、用户设置与 auto 模式规则、Windows 入口与垫片 |
| [CC010 Claude Code 上的会话](claude-code/CC010-sessions.md) | 主会话指令、worker 会话的创建参数与平台约束 |
| [CC011 Claude Code 上的角色解析](claude-code/CC011-role-resolution.md) | 角色解析依赖的宿主机制 |
| [CC012 Claude Code 宿主集成与 hooks](claude-code/CC012-host-integration-and-hooks.md) | 宿主集成 `claude-code` 与 hooks |
| [CC013 Claude Code 会话适配器](claude-code/CC013-session-adapter.md) | 会话适配器 `claude-app` / `claude-headless` |
| [CC014 Claude Code 上的人类渠道](claude-code/CC014-channels.md) | `in-session` 与 `teams-chat` 渠道 |
| [CC016 Claude Code 主会话的问题流程 skill](claude-code/CC016-question-flow-skill.md) | 主会话的问题流程 skill |
| [CC018 Claude Code 中的 workdeck 消息与插件 manifest](claude-code/CC018-workdeck.md) | 注入消息的标记与 workdeck 消息、workdeck 插件 manifest |
| [CC019 Claude Code 上的例行会话](claude-code/CC019-routine.md) | 例行会话的启动、每次运行、护栏与允许规则、停止与归档 |
| [CC022 Dashboard 常驻服务（Windows）](claude-code/CC022-dashboard-service.md) | Dashboard 常驻服务在 Windows 上的做法 |
| [CC030 Claude Code 上的自我更新](claude-code/CC030-self-update.md) | 自我更新的载入时机与生效方式、会话中的 `tsw host render` |
| [CC031 Claude Code 上的 tsw host update](claude-code/CC031-host-update-command.md) | `tsw host update` 在 Claude Code 上的步骤 |
| [CC033 关闭 Claude app 时自动更新](claude-code/CC033-update-on-app-close.md) | 关闭 Claude app 时自动更新 |
| [CC037 Claude Code 上 worker 会话的标题与归档](claude-code/CC037-worker-session-titles.md) | worker 会话的标题与归档：实测与做法 |
| [CC038 Claude Code 上的备用会话](claude-code/CC038-spare-sessions.md) | 备用会话 |
| [CC041 Claude Code 评审器的模型列表](claude-code/CC041-reviewer-models.md) | `claude-headless` 评审器的模型列表 |
| [CC045 Claude Code 中搜集偏好候选](claude-code/CC045-preference-candidates.md) | 任务结束时由子代理搜集偏好候选：启动方式、说明来源、worker 与主会话的步骤、用户确认 |
| [CC048 Windows 终端中的交互](claude-code/CC048-windows-terminal.md) | Windows 终端中的交互 |
| [CX001 Codex 上的会话与角色](codex/CX001-sessions-and-hosts.md) | 没有 Claude 时的角色组合、Codex 宿主能力对照、hooks、评审器、缺口与原型（T369） |
| [CX004 Codex 评审器](codex/CX004-reviewer.md) | `codex-app-server` 一次性线程与 `codex-exec` 回退 |
| [CX006 Codex 宿主集成](codex/CX006-host-integration.md) | Codex 宿主子项目的范围、选用、实测清单、测试层级、阶段与风险（T371，已搁置，实现在标签 `archive/codex-host-t371`） |
| [CX009 Codex 上的安装](codex/CX009-install.md) | Codex 上的安装 |
| [CX011 Codex 上的角色解析](codex/CX011-role-resolution.md) | 按调用 `_meta` 的角色解析 |
| [CX012 Codex 宿主集成](codex/CX012-host-integration.md) | Codex 插件与 render、hooks 与护栏、能力声明 |
| [CX013 Codex 会话适配器](codex/CX013-session-adapters.md) | worker 线程的两种适配器、承载与派发、侧栏分组与标题 |
| [CX018 Codex 上 worker 的聚合显示与 workdeck](codex/CX018-workdeck-aggregation.md) | 没有父子会话时 worker 的聚合显示与 workdeck |
| [CX041 Codex 评审器的模型列表](codex/CX041-reviewer-models.md) | `codex-app-server` 评审器的模型列表 |
| [CX042 Codex 评审线程的归档与续用](codex/CX042-reviewer-thread-archive.md) | 评审线程的归档与续用 |
| [CP001 GitHub Copilot app 宿主](copilot/CP001-sessions-and-hooks.md) | Copilot app 作主宿主的范围、能力对照、阶段 0 App 探针结果与待验证项 |
| [CP004 Copilot CLI 评审器](copilot/CP004-reviewer.md) | `copilot-cli`：`copilot -p` 一次性只读评审 |
| [CP006 Copilot 插件](copilot/CP006-plugins.md) | 用户级插件包、render 生成的说明、宿主文字的槽位与词表、常驻进程、安装与项目 |
| [CP008 Copilot app 上的护栏](copilot/CP008-guardrails.md) | 失败方式、Copilot 工具与 hook 输入的解析、输出与放行 |
| [CP010 Copilot app 上的会话](copilot/CP010-sessions.md) | 主会话与仓库登记、worker 的创建参数（App 建 worktree）、平台约束 |
| [CP012 Copilot app 宿主集成与 hooks](copilot/CP012-host-integration-and-hooks.md) | 宿主集成 `copilot`、hook 事件与身份 |
| [CP013 Copilot app 会话适配器](copilot/CP013-session-adapter.md) | `copilot-app` 的能力声明、权限映射与 interactive 动作 |
| [CP019 Copilot app 上的例行会话](copilot/CP019-routine.md) | 例行会话的启动、定时与关闭 |
| [CP029 Copilot app 中给用户看的文件链接](copilot/CP029-outputs-in-work-dir.md) | 主会话与 worker 给每个文件本机路径与 Dashboard 地址两个链接，分别在 workdeck 门户与 App 中打开 |
| [CP030 GitHub Copilot app 上的自我更新](copilot/CP030-self-update.md) | GHCP 1.7.0 / 1.0.124-3 的 `/mcp reload` 原地重载、hooks 生效实测与零中断更新流程 |
| [CP041 Copilot CLI 评审器的模型列表](copilot/CP041-reviewer-models.md) | `copilot-cli` 评审器的模型列表 |
