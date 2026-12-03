# DN043 任务上下文检索

## 1. 主会话在什么时候需要哪些历史

| 场合 | 需要的历史 | 主要来源 |
| --- | --- | --- |
| 受理新任务（T01–T04） | 是否与已有任务重复；同仓库 / 项目的相关任务与成果；可能的依赖；用户在类似问题上的既有决定 | 目录检索（§2）、用户决定（DN044 §1） |
| 派发（T07） | 依赖任务的当前交付与结论；相关历史任务中可复用的成果；适用的用户偏好 | 依赖的卡片与产出、主会话选定的相关任务 |
| 主会话判断（DN016） | 判断依据：任务书原文、用户既有决定、配置策略、其他任务产出 | 用户决定、目录与读取工具 |
| 核验与验收（T17–T18） | 本任务各轮评审、决定记录、此前的主控反馈、PR 与产出 | 本任务历史（`context_task`） |
| resume 导入任务（DN005） | 原任务书、最后 brief、已有报告、PR、待答问题 | 导入事件与 `legacy/` 成果 |

## 2. L2 检索索引

### 2.1 任务卡片

每个任务有一张紧凑的**任务卡片**，是检索返回的基本单位，一般 300–600 字：

```json
{
  "task_id": "T241",
  "title": "[example-app] CSV 导出功能",
  "repo": "example-app",
  "project_ids": ["example-app"],
  "kind": "code",
  "status": "done",
  "lifecycle": "完成·待用户验收",
  "revision": 1,
  "keywords": ["CSV 导出", "流式写出", "大数据量分页", "导出权限", "下载链接过期"],
  "summary": "为报表页增加 CSV 导出：服务端流式写出，支持 10 万行分页，导出链接 24 小时过期；PR 已合并并部署到测试环境。",
  "outcomes": [{"type": "pr", "ref": "https://github.com/example-org/example-app/pull/42", "label": "PR42 · merged"}],
  "dependencies": ["T238"],
  "last_activity": "2026-11-04T13:32:47Z",
  "card_revision": {"task_revision": 1, "output_generation": 2, "stale": false}
}
```

卡片的来源：

- 结构化字段（标题、仓库、状态、依赖、产出）由 tsw 从 L1 直接生成；
- `keywords`（通常 4–8 个具体短语）与 `summary`（一两句话的实际成果）由**主会话在 T18 验收时**写入（`task_summary` 工具，`task.summary_recorded` 事件），依据已读的任务书与交付；任务受理时先写一版基于任务书的关键词，验收时补全成果；
- 没有主会话写入的关键词时：导入任务取 §4 的旧关键词记录，其余任务由 tsw 从标题与任务书生成初版（`keyword_source: generated`，标为 `stale`）；摘要缺失时以任务目标的开头代替并标出（`summary_source: goal`）；
- 卡片绑定任务 revision 与产出 generation（已登记产出的摘要），任一变化都把卡片标为 `stale`，在下次验收或主会话补写时更新。

### 2.2 全文与关键词索引

`cache/context.sqlite` 包含：

| 索引 | 内容 | 用途 |
| --- | --- | --- |
| `cards` | 全部任务卡片（含已归档、已取消、导入的只读任务） | 目录检索 |
| `aliases` | 仓库缩写、项目别名、术语同义词（如 “FE” ↔ `frontend-web`） | 查询扩展 |
| `fts_docs` | FTS5 全文：任务书、报告 md 文本、决定记录、评审摘要、用户决定 | 关键词在卡片里没出现时的补充召回 |

中文分词：FTS5 默认的 `unicode61` 分词器不切分中文。tsw 使用 `trigram` 分词器（本机 Python 自带 SQLite 3.49.1 已验证可用）；trigram 只能匹配不少于 3 个字符的片段，因此少于 3 个字符的查询词（如“评审”）改用 `LIKE` 子串匹配，并只在卡片与别名表上执行以控制开销。

### 2.3 检索工具

| 工具 | 输入 | 输出 | 说明 |
| --- | --- | --- | --- |
| `context_catalog` | 范围（repo / project / global）、查询词、`limit`（默认 8）、`offset` | 卡片列表与 `next_offset` | 排序：点名任务与硬依赖（总在结果中，不受分页影响）> 关键词与别名命中 > 全文命中 > 最近活动；返回结果不足一页不代表没有更多，需看 `next_offset` |
| `context_read` | 任务 ID 列表、部分（spec / report / decisions / reviews / outputs）、`reason` | 指定部分的全文，按 `context.max_chars` 分页 | 必须写理由（审计，也避免过度读取）；只读 L0 引用的原始材料 |
| `context_search` | 查询词、范围 | 全文片段（含出处任务与位置） | 卡片召回不到时使用 |
| `context_decisions` | 主题词（可选）、类型（`kind`：`standing` / `task` / `one_time`）、范围（全局 / 仓库 / 任务；仓库范围可加 `project`）、`limit`、`offset` | 相关用户决定与偏好（DN044 §1）与 `next_offset` | 主会话判断时引用依据；不写主题词时列出范围内全部，受理时据此列全长期偏好（DN044 §1.1） |
| `context_task` | 任务 ID | 本任务的完整过程：各 attempt、评审轮次、决定、反馈、输入请求 | 核验与验收 |

所有工具只读，不改变任务状态；返回内容都带出处（任务 ID、文件路径、事件序号），主会话据此写决定依据。`context_read`、`context_search` 与全局范围的 `context_catalog` 记 `context.read` 审计事件（§3.1），它不属于任何任务、不改变投影。

写入卡片与偏好的是两个主会话工具（需要调度租约）：`task_summary`（关键词、摘要与阶段 `intake` / `acceptance` / `update`，记 `task.summary_recorded`）与 `preference_record`（DN044 §1）。维护：`tsw context rebuild`（终端）与主会话的 `context_rebuild` 工具（DN015 §7 的同类维护，记 `maintenance.performed`）。

### 2.4 索引更新与新鲜度

- 写路径第 6 步在归约 L1 的同一事务中把受影响的任务写入 `index_queue`（带触发事件序号）；tsw 在提交锁之外增量处理队列，更新卡片结构字段与全文索引，处理完一项才删除该项。
- L2 记录 `indexed_seq`，只有当所有序号 ≤ 该值的队列项都已处理完时才推进。`index_queue` 丢失或 L2 被删除时，从 `indexed_seq` 之后的事件重新生成队列；L2 整体丢失时 `tsw context rebuild` 全量重建。
- 检索时若 `indexed_seq < projected_seq`，先处理队列；处理不完时结果带“索引落后”标记，并对落后任务退回 L1 的结构化过滤（按仓库、依赖、标题匹配），不会因为索引未更新而漏掉点名任务和硬依赖；落后任务的全文片段在补齐前不可检索，结果中明确标出。
- 关键词与摘要缺失或 `stale` 的卡片照常参与检索并标注，不能因为零命中而被排除。

## 3. 主会话与 worker 的读取方式

### 3.1 主会话：分层读取

主会话的 skill 规定以下顺序，避免一次读入大量历史：

1. 先完整理解当前请求与任务书；
2. 用 `context_catalog` 在同仓库 / 项目范围检索（点名任务与硬依赖自动包含），浏览卡片；
3. 只对入围任务用 `context_read` 展开需要的部分，写明理由；
4. 有具体缺口时再扩大范围（`global` 或 `context_search`），而不是一开始就全量读取；
5. 判断与验收时，决定的依据引用卡片或原文出处。

每次 `context_read` 与扩大检索都记入事件（`context.read`，含理由与读取量），便于事后看到主会话依据了哪些历史。

### 3.2 worker：由 brief 提供，可读全部

- 派发时，tsw 在 brief 中生成“背景”一节：依赖任务的卡片与产出链接、主会话选定的相关历史任务（附选择理由）、适用的用户决定与偏好。适用的长期偏好由主会话判断后写进目标，tsw 只核对目标中引用的偏好编号（DN044 §1.1）。
- brief 同时列出该 attempt 的**推荐读取集合**：本任务、其依赖、brief 中列出的相关任务与用户决定条目。集合随 brief revision 变化，记入 `task.dispatch_started` / `attempt.continued` 事件。它是 worker 读取的起点，不是限制：读取其他任务不会写错状态（用户 2026-11-08 决定放宽，DN008 §12）。
- 各检索工具对两种角色的范围：

| 工具 | 主会话 | worker |
| --- | --- | --- |
| `context_catalog` | 任意范围 | 任意范围；推荐读取集合内的卡片排在前面 |
| `context_read` | 任意任务 | 任意任务（只读） |
| `context_search` | 任意范围 | 任意范围 |
| `context_decisions` | 任意范围 | 任意范围；brief 列出的条目与本任务的决定排在前面 |
| `context_task` | 任意任务 | 任意任务（只读） |

- worker 只能读取其他任务，不能操作它们：写工具仍只限本任务（DN008、CC008 §5.3）。

## 4. 导入的历史如何进入索引

- 每个导入任务生成卡片：标题、仓库、状态等来自导入事件；关键词优先取 orchestrator-agent 的 `metadata/task-keywords/records`（当前 387 条记录，含关键词、项目与已核对的产出引用）。导入时把这些记录原样复制到 `legacy/orchestrator-agent/metadata/`，并在 `import.task_imported` 事件中写入实际采用的关键词、项目映射、记录文件路径与旧仓库提交 SHA；之后重建 L2 只读 `TSW_HOME` 内的数据，不再访问旧仓库。没有记录的任务用标题与任务书生成初版并标为 `stale`。
- `legacy/` 下的报告抽取文本（HTML 去标签）进入全文索引；引用在数据目录内解析（DN005）。
- 只读任务的卡片与原文可以被检索和引用，但不能 resume（DN002 §3.5）。
