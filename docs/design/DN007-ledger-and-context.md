# DN007 账本存储、投影与任务上下文检索

- 状态：设计草案（T233 r4）；L2 第一阶段按 §7 实现（T275）；DN044 §1.1 受理与派发时使用长期偏好、DN044 §1.2 偏好的管理（T287）；DN045 任务结束时搜集偏好候选（T288）
- 日期：2026-11-05；2026-11-12 补充 §7
- 相关：[DN001 总体架构](DN001-architecture.md) · [DN002 任务状态机](DN002-task-state-machine.md) · [DN003 统一配置](DN003-unified-config.md) · [DN005 历史导入与 resume](DN005-history-import-and-resume.md) · [DN006 插件层](DN006-plugin-layer.md)

## 1. 要解决的问题

TaskSteward 对历史信息有两类读取需求，性质完全不同：

| 需求 | 读者 | 要求 |
| --- | --- | --- |
| **系统读状态**：守卫判定、调度、名额与资源、状态页、通知 | tsw 核心（程序） | 精确、一致、快；不能每次重放全部历史 |
| **主会话读历史上下文**：规划新任务时找相关任务与依赖、派发时给 worker 准备背景、验收时核对本任务过程、判断时引用依据（DN016） | 主会话与 worker（模型） | 找得准、读得少；在模型的上下文预算内拿到足够依据 |

DN001 §6 只定义了事件格式和“JSONL 账本为唯一事实、SQLite 投影可重建”，DN015 定义了数据目录与存储接口。本文补齐：存储分层、投影结构、读写路径、恢复，以及主会话与 worker 如何检索历史任务信息。

## 2. 三层存储

![存储分层与读取路径](diagrams/storage-and-context.svg)

图源：[diagrams/storage-and-context.mmd](diagrams/storage-and-context.mmd)

| 层 | 位置（`TSW_HOME` 下） | 内容 | 性质 | 是否备份 |
| --- | --- | --- | --- | --- |
| L0 事件账本 | `ledger/events/`、`ledger/imported/` | 全部事件（DN001 §6.2 格式），活动分段 + 封存的 `.jsonl.gz`；导入的旧系统原始卷 | **唯一事实**，只追加，原字节不改 | 是 |
| 原始材料 | `todo/`、`runs/`、`legacy/` | 任务书、brief、报告、评审证据、决定记录、验收记录、导入的旧成果 | 由事件引用（路径 + 内容摘要），只经 tsw 写入 | 是 |
| L1 检查点与投影 | `cache/checkpoints/`、`cache/state.sqlite` | 当前状态的结构化表（§3），供守卫与状态页使用 | 由 L0 归约得到，**可丢弃、可重建** | 否 |
| L2 检索索引 | `cache/context.sqlite` | 任务卡片、关键词与别名、全文索引（DN043 §2） | 由 L0 与原始材料生成，**可丢弃、可重建** | 否 |

原则：

- 任何决定只依据 L0（经 L1 的归约结果）；L2 只用于“找”，不能作为守卫或验收的依据。
- L1、L2 丢失或损坏时，用 `tsw ledger rebuild` / `tsw context rebuild` 从 L0 和原始材料完整重建；备份恢复后同样重建（DN015 §5）。
- 摘要只覆盖账本 JSON 文本和报告等文本材料，不对可执行文件求哈希。

## 3. L1 投影

### 3.1 表结构

每张表的每一行都记录 `source_seq`（最后一次改变它的事件序号），便于核对新鲜度与审计。

| 表 | 主键 | 主要列 | 供谁使用 |
| --- | --- | --- | --- |
| `tasks` | task_id | title、repo、project_ids、kind、status、revision、reviewer（任务显式指定的字段，缺省为空对象，DN003 §3.1）、self_review（`required` / `off`，`NULL` 继承）、definition_hash、lifecycle、last_activity、last_record（任务最近一次业务变化的时间，导入、检索卡片、会话改名与归档、任务归档等收尾记账以及任务结束后的记录不更新；任务流按它排列，DN027，T304、T352）、stale、archived | 守卫、状态页、目录 |
| `dependencies` | (task_id, dep_id) | bound_revision、kind（显式 / 推断）、reason | G-DEP、依赖失效传播 |
| `attempts` | (task_id, attempt) | phase、session_ref、session_adapter、generation、generation_valid、workdir、branch、controller | R-ATTEMPT、对账、G-ONE-ATTEMPT |
| `review_cycles` | (task_id, attempt, cycle) | rounds、base_budget、orchestrator_extension、user_extension、last_reviewed_head、thread_ref | E01 / E04 / E05、G-SUBMIT |
| `review_rounds` | (task_id, attempt, round) | cycle、head、reviewer（开轮时的选择及允许集合，DN004 §3.2）、repos、verdict、reviewed_head、decision | E02 重试、G-SUBMIT、G-ACCEPT |
| `findings` | (task_id, attempt, round, finding_id) | cycle、severity、disposition、decision_ref | G-SUBMIT 只读取当前 attempt、当前提交周期的意见 |
| `decisions` | decision_id | task_id、trigger、decision、rationale、basis_refs、confidence | 验收报告、决定摘要、主会话判断 |
| `input_requests` | request_id | task_id、status、context_binding、channels、resolved_by | T11 / T12 |
| `user_decisions` | ref | task_id（可空）、kind、text、scope、verified_source | G-USER、偏好检索（DN044 §1）；第一阶段只由 `user.preference_recorded` 写入，其他用户决定由 L2 从事件中抽取（§7.2） |
| `preference_revocations` | ref | reason、verified_source、revoked_at | 偏好的撤销（DN044 §1.2），只由 `user.preference_revoked` 写入 |
| `task_summaries` | task_id | keywords、summary、stage、bound_revision、bound_outputs | 卡片的关键词与摘要（DN043 §2.1、DN007 §7.2） |
| `outputs` / `pull_requests` | (task_id, output_id) | type、form、delivery、ref、verified_at、evidence | G-ACCEPT、目录 |
| `resource_claims` | (resource, owner_task) | status、released_by | G-RES |
| `slots` / `leases` | — | 占用名额的任务、调度租约持有者与机器 | G-SLOT、G-LEASE |
| `lease_stood_down` | session_id | 让出租约的方式（release / takeover）与时间；同一会话再次领取时删除，持有比让出更晚的租约也视为已领回 | 会话开始时不自动领回（DN010 §4） |

### 3.2 写路径

写命令（MCP 工具、CLI、渠道回调、后台轮询器）共用两把锁：

- **共享写闸**（DN015 §4）：只用于和备份、静止互斥，多个写命令可同时持有；
- **提交锁**：同一数据目录同一时间只有一个写命令进入下面的第 2–6 步。写命令都很短，串行化的代价可以接受，换来 L0 与 L1 的顺序一致。

一次写命令的顺序：

1. 取共享写闸，检查静止标记；
2. 取提交锁；
3. 调用统一归约入口 `reduce_to(ledger_tail)`：在 SQLite 事务（`BEGIN IMMEDIATE`）内读取 `projected_seq`，按序归约 `(projected_seq, ledger_tail]` 的事件，已应用的序号一律跳过，保证每个事件恰好归约一次、且按顺序；
4. 读取 L1 当前行与 `expected_version`，按 DN002 守卫校验；
5. 追加事件到 L0 活动分段（原子写，带前序摘要，`expected_sequence = ledger_tail`）；
6. 再次调用 `reduce_to`，在**同一个 SQLite 事务**中：归约新事件、更新 `projected_seq`，并把需要更新卡片或全文索引的任务写入 `index_queue` 表；
7. 释放提交锁与共享写闸。

故障窗口：第 5 步成功、第 6 步之前中断时，事件已提交、L1 落后。任何后续读写都会先经第 3 步的 `reduce_to` 补齐，`index_queue` 也在同一事务中补齐，不会丢失待索引项。

### 3.3 读路径与新鲜度

- 守卫、调度与状态页只读 L1，不读 L0。
- 每次读之前比较 L1 的 `projected_seq` 与 L0 活动分段末端序号；落后时经提交锁调用同一个 `reduce_to` 补齐（读者不自行归约），超前或链摘要不匹配时拒绝写命令并提示 `tsw ledger audit`。
- 账本中出现当前 tsw 不认识的事件类型（例如数据目录曾被更新版本写入）时，归约在该事件前停止并回滚本次事务，报告 `UNSUPPORTED` 并提示升级：写命令和依赖投影的读取都拒绝，不会跳过未知事件得出错误的状态；`tsw ledger tail` / `audit` 等不依赖投影的命令照常可用。
- 状态页由 L1 渲染；渲染不改变任何业务时间。

### 3.4 检查点与重建

- 每 `ledger.checkpoint_every` 个事件（默认 64）或分段封存时，把 L1 的完整快照写为内容寻址的检查点文件，记录 `projected_seq`、各表行数与快照摘要。
- `cache/state.sqlite` 丢失时，从最近的检查点恢复，再归约其后的事件，不读更早的封存分段。
- 检查点也丢失或校验失败时，`tsw ledger rebuild` 流式读取全部分段（含导入卷的归约结果），重建 L1 并重新生成检查点。
- 归约规则或表结构的版本号写入检查点；版本变化后旧检查点作废，需显式 rebuild。
- T510 增加 `tasks.reviewer`，归约版本从 9 升至 10。按 DN030 的投影更新流程停止旧写入，用新版本执行 `tsw ledger rebuild`，重新渲染并重启宿主。旧事件不改写，缺少覆盖的任务仍用全局默认。旧版本不识别任务覆盖，不能在有覆盖的任务执行中降级；回退前先结束这些任务和在途评审，再用目标版本重建投影。
- T516 增加 `tasks.self_review`，归约版本从 10 升至 11。旧登记事件和导入任务默认继承，旧更新事件保留已有覆盖；重建不按当前配置推断历史模式。升级同上；降级前须结束相关任务或清除覆盖，并处理在途评审，否则旧版本可能忽略强制开启的要求。
- T524 增加 `tasks.worker`、`attempts.worker_model` / `worker_effort` 与 `spares.model` / `effort`（[DN051](DN051-model-guidance.md)），归约版本从 11 升至 12。旧事件缺少这些字段时无损归约；升级同上。降级至旧版本前须先结束使用任务级 `worker` 覆盖的活动任务或以 `worker={}` 清除覆盖、排空在途评审、从 `config/task-steward.json` 移除 `model_guidance`，切回目标版本后运行 `tsw ledger rebuild`，再重新 `tsw host render` 并重启宿主。

此处原有的内容已移到独立文档：[DN043 任务上下文检索](DN043-context-retrieval.md)、[DN044 长期偏好](DN044-preferences.md)、[DN045 任务结束时搜集偏好候选](DN045-preference-candidates.md)。

## 4. 配置

```json
{
  "ledger": {"segment_max_mb": 16, "checkpoint_every": 64},
  "context": {
    "catalog_page_size": 8,
    "max_chars": 20000,
    "fts_tokenizer": "trigram",
    "short_query_fallback": "like_cards_only",
    "require_read_reason": true
  }
}
```

## 5. 与 orchestrator-agent 的对应

| 方面 | orchestrator-agent | TaskSteward |
| --- | --- | --- |
| 事实来源 | `runtime/events.jsonl` + 压缩卷 | L0 事件分段（相同思路，新格式），旧卷原字节导入 |
| 当前状态 | `runtime/state.json` 与 `.local/current/` 投影、检查点 | L1 SQLite 投影 + 内容寻址检查点 |
| 相关性检索 | `context catalog` → `context read --reason`，关键词 metadata 独立维护 | 相同的分层读取，卡片与关键词由验收时写入，增加 FTS 与用户决定检索 |
| 用户约定 | 写在 `AGENTS.md` 的长文本中，每次会话常驻 | 结构化的用户决定与偏好，按需检索、带来源、可覆盖 |

## 6. 待验证假设

| 编号 | 假设 | 不成立时 |
| --- | --- | --- |
| C1 | 运行环境的 Python 自带 SQLite 支持 FTS5 与 `trigram` 分词器（本机 3.49.1 已验证） | 退化为卡片与别名上的子串匹配，全文检索不可用 |
| C2 | 卡片 + 分层读取足以让主会话在上下文预算内找到相关任务（以当前约 230 个历史任务做 A/B：给定已知相关任务，检查召回率与读取量） | 增加关键词覆盖或引入向量检索插件（后续设计） |
| C3 | 在目标规模（数千任务、数十万事件）下，冷启动从检查点恢复与增量归约在秒级完成 | 调整检查点间隔与分段大小 |

## 7. 实现差距与分阶段交付（T275，2026-11-12）

### 7.1 核对结果

T275 开始时 DN043 §1–§4 的检索部分都没有实现：

| 设计 | 当时的实现 |
| --- | --- |
| L1 `index_queue`（§3.2 第 6 步） | 表存在，归约时每个带任务的事件都写入一行，但没有消费者，只增不减 |
| L1 `user_decisions`、`project_ids` | 没有；用户决定分散在 `input_requests`、`follow_ups` 的 resolution 与各事件的 `source` 中 |
| 事件 `task.summary_recorded` `context.read` `user.preference_*`（DN002 §7） | 没有定义，也没有归约规则 |
| L2 `cache/context.sqlite`、`tsw context rebuild` | 没有 |
| `context_*` 工具（DN011 §2） | 没有；配置 `context.*` 已有校验但无人使用 |
| 导入任务的关键词（DN043 §4） | 旧记录已复制到 `legacy/orchestrator-agent/metadata/task-keywords/`（`index.json` 指向 230 个任务的当前记录，`records/` 共 387 个文件含历史版本），但 `import.task_imported` 事件没有写入采用的关键词 |
| brief 的“背景”一节（DN043 §3.2） | 没有；推荐读取集合只有本任务与依赖 |
| 导入的候选约定（DN044 §1） | 没有；旧系统的 `AGENTS.md` 不在数据目录中，现有数据无法生成候选 |

### 7.2 第一阶段（T275）

- **事件**：新增 `task.summary_recorded`（主会话，绑定当时的 revision 与产出摘要）、`context.read`（审计：读者、任务、部分、理由、读取字符数，不属于任何任务）、`user.preference_recorded`。三者只写入新表 `task_summaries`、`user_decisions`（或不写表），已有投影仍然有效，不提升 `REDUCER_VERSION`、不需要 `tsw ledger rebuild`。
- **L2 的数据来源**：索引器按序读取 L0 中 `indexed_seq` 之后的事件，得到受影响的任务与用户决定，再从 L1 与原始材料重新生成这些任务的卡片和全文条目，最后推进 `indexed_seq`（同时记下该序号的事件摘要），并删除 L1 `index_queue` 中不超过它的行。L2 的版本、所记摘要与账本不一致或文件损坏时自动全量重建（L2 只是缓存，不需要像 L1 一样显式 rebuild）。索引更新在提交锁之外进行（只在读取 L1 快照时短暂持有），多个读者用独立的 `context` 锁串行化。
- **历史上的用户决定**：任务答复（`input.resolved`）、用户验收与退回、需求变更、follow-up 的用户处置、配置授权等事件中带 `VerifiedSource` 的部分，由 L2 抽取为可检索的用户决定（`task` 或 `one_time` 类型，绑定任务与 revision），不写入 L1。只有 `user.preference_recorded` 是长期偏好。同范围的新偏好替代旧偏好（`superseded_by`）；更窄范围的只在其范围内优先：按仓库或任务查询时旧偏好标 `overridden_by` 且不可作为依据，范围外照常有效，全局查询时标出 `overridden_in`。项目范围的偏好只在任务的 `project_ids`（或仓库名）包含该项目时适用。改号（`task.renumbered`）之前的时间线与用户决定归入新编号，之后占用旧编号的任务不继承它们。
- **卡片关键词**：主会话写入 > 导入任务的旧记录（按 `legacy/.../task-keywords/index.json`）> 生成初版（标签、反引号中的标识符、英文标识符与标题短语，标为 `stale`）。生成初版和读取旧记录都在重建时完成，不写事件：现有任务的“回填”就是一次 `tsw context rebuild`；主会话之后对需要的任务用 `task_summary` 补写。
- **别名**：配置 `repositories.<名>.aliases`、标题中方括号标签与仓库的对应（如 `[tsw]` ↔ `task-steward`，同一标签多数任务指向同一仓库时采用）。旧记录的 `project_ids` 不作别名（项目与仓库并非一一对应，扩展会把整个仓库带进结果），项目范围按卡片的 `project_ids`（没有时取仓库名）匹配。
- **检索**：查询词按空白与标点切分并经别名扩展；不少于 3 个字符的词查 FTS5 trigram 全文，少于 3 个字符的词只在卡片与别名上做子串匹配。卡片按点名任务与硬依赖（单列在 `pinned`）> 主会话写入或旧记录的关键词命中 > 标题、仓库与标签命中 > 摘要与生成关键词命中 > 全文命中 > 最近活动排序（生成的关键词大多重复标题，只与摘要同权）；查询中的任务 ID 视为点名。索引落后且当场补不齐时，落后任务按 L1 的标题与仓库过滤参与结果并标注 `index_lag`。
- **工具与角色**：DN043 §2.3 的五个只读工具对主会话与 worker 都开放（DN043 §3.2 的表）；worker 的推荐读取集合与本任务排在前面，不给范围时 worker 缺省在本任务的仓库内检索、主会话缺省为 global。`task_summary`、`preference_record`、`context_rebuild` 只给主会话。`task_read` 对 worker 的读取集合限制不在本阶段改变。
- **skill**：主会话受理新任务时先用 `context_catalog` 在同仓库 / 项目范围查重复、相关任务、可能的依赖，用 `context_decisions` 查用户既有决定，需要时 `context_read`，有缺口再扩大范围；受理时写初版关键词，技术验收时 `task_summary` 补全。worker 说明增加检索工具的用法。

### 7.3 第二阶段（后续任务）

- 导入候选约定：重新从旧系统取得 `AGENTS.md`，生成 `user.preference_candidate`，交用户核对后经 `preference_record` 的 `candidate` 记录（DN045，不再另设 `user.preference_confirmed`）；第一阶段的 `context_decisions` 已为每条结果给出 `usable_as_basis`，候选约定接入后为 `false`。
- brief 的“背景”一节：派发时由卡片、主会话选定的相关任务与适用的用户决定生成，并扩充推荐读取集合（DN043 §3.2）。其中长期偏好按 DN044 §1.1 由主会话写进目标（T287），这里不再由 tsw 生成。
- `task_read` 的 worker 读取范围与 DN011 §2 对齐。
- 术语同义词表（配置或主会话维护）、按 C2 的结果决定是否引入向量检索插件（§6）。
