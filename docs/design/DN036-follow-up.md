# DN036 follow-up

## 1. follow-up：任务之后要做的事

用户 2026-11-11 要求（T270）：每个任务可以带零到多条 follow-up，记录本任务不做、但之后可能要做的事，方便之后一键转成任务。起因是 T260：交付时还有 8 项没做，用户在 worker 会话里要求“记录在这个 task 的 follow up 里面”，但 worker 和主会话都没有对应的工具，最后只能把整份清单登记成一个关联任务（T269），8 项挤在一起，也没有和 T260 结构化关联。

**定义**（用户 2026-11-12，T276）：follow-up 是将来可能变成一个任务去执行的事。一般是执行任务时发现了需要解决的事，但它和本任务关系不大或受限于 context，适合以后开一个新任务来做，暂时优先级又不高，所以先停放；记录主要是为了防止忘记。请用户验收或检查本任务、本任务自身的待办步骤、等待评审或反馈的状态、没有发现具体问题的假设性想法都不是 follow-up（见下文“与其他记录的边界”）。

follow-up 不是任务状态：记录、修改、转为任务或驳回都不改变任务的状态、revision、提交或验收，也不进入状态图。

**字段**

| 字段 | 含义 |
| --- | --- |
| `follow_up_id` | `F-<任务>-<n>`，在任务内递增，不复用 |
| `title` / `detail` | 标题（一行）与说明（可多行：背景、已知信息、建议做法、外部反馈的位置） |
| `kind` | `remaining`（本任务未完成或延后的部分，包括批准延后的评审阻断项）、`out_of_scope`（执行中发现的、本任务范围之外的问题，T264 复盘 A12）或 `idea`（改进建议）；缺省为 `remaining` |
| `severity` | 可选：`high` / `medium` / `low`。范围外发现（尤其安全问题）必须给出 |
| `recheck_after` | 可选的复查日期：用户决定“暂不处理”时记下，条目保持 `open`，到期前不在 `attention` 中列出；决定附用户来源 |
| 来源 | 记录在哪个任务、哪个 revision，谁（`worker` 附 attempt 与会话、`orchestrator`）在何时（事件时间与账本序号）记录；出于用户原话时附来源：worker 引用 hook 在本会话记录的用户消息编号（`message_ids`），主会话引用 hook 为该任务记录的消息编号，或附用户在主会话中原话的 `user_source`（`target` 为 `[任务, revision, "follow_up"]`）。tsw 只用记录的原文构造来源，不采信转述 |
| `status` | `open`（待处理）、`converted`（已转为任务）、`dismissed`（已驳回）。后两者是终态：要重新考虑一条已驳回的事项时记一条新的 follow-up |
| `converted_to` | 转成的任务 ID（`converted` 时） |
| 处理记录 | 转为任务或驳回的时间、操作者与理由；用户决定的附用户原话 |

**事件**（不改变任务状态；递增源任务的 `version`，更新最近记录时间，但不算业务变化）：

| 事件 | 记录者 | 内容 |
| --- | --- | --- |
| `follow_up.recorded` | W / O | 一条或多条新的 follow-up（字段如上），同一事件中分配编号 |
| `follow_up.updated` | W / O | 修改 `open` 的 follow-up 的标题、说明、类别或严重度，或（主会话）记下用户“暂不处理”的决定与复查日期，附修改理由；用户决定的附用户来源 |
| `follow_up.converted` | O | 一条或多条 `open` 的 follow-up 转为任务：`converted_to`、方式（`new`：同一命令中登记的新任务；`existing`：并入已登记的任务）；可附用户来源 |
| `follow_up.dismissed` | O | 驳回一条或多条 `open` 的 follow-up，附理由；用户决定的附用户来源 |

**谁在什么时候可以记录与处理**

| 操作 | worker | 主会话 |
| --- | --- | --- |
| 记录（`follow_up_record`） | 自己是任务当前 attempt 绑定的 live 会话时（`in_progress`、`waiting_user`、`verifying`、`done`）：执行中随时、提交前、提交后到用户验收前都可以；用户在本会话中要求记录时引用 hook 记录的消息编号 | 除 `archived` 以外的任何状态，包括 `accepted` 与 `cancelled`（例如用户验收时说“这个记成 follow-up”）；需要用户原话时附来源 |
| 修改（`follow_up_update`） | 只改自己（同一任务的 worker）记录的、仍为 `open` 的条目，时机同上；不能设复查日期 | 任何 `open` 的条目，任务不是 `archived`；用户决定暂不处理时设复查日期并附用户来源 |
| 转为任务（`follow_up_convert`） | — | 持租时；先问用户（§“验收时”） |
| 驳回（`follow_up_dismiss`） | — | 持租时，附理由；用户决定的附用户原话 |

worker 在任务被用户验收之后不能再记录：hook 在 `accepted` / `cancelled` / `archived` 时不记录 worker 会话中的用户消息（DN034 §2），此时由用户在主会话中提出，主会话记录。

**转为任务**：主会话用 `follow_up_convert` 把一条或多条 `open` 的 follow-up（可以来自不同任务）转成一个任务，二选一：

- 新任务：同一命令中登记新任务（T01，`task.registered` 记录 `follow_up_of`：来源任务与 follow-up 编号），然后每个来源任务一条 `follow_up.converted`。新任务的标题、仓库、类型、目标与验收可以给出；不给目标时由 follow-up 生成（“来自 Txxx 的 follow-up”加每条的编号、标题与说明），不给验收时每条 follow-up 生成一项“完成 F-…：标题”；只有一条时标题默认取它的标题。仓库与类型缺省取来源任务的（来源跨仓库时必须给出）。新任务照常 `intake`，由主会话规划；是否依赖来源任务由 `task_plan` 决定，不自动添加。
- 并入已有任务：目标任务须已登记且不是 `accepted` / `cancelled` / `archived`。只建立关联（目标任务的 `follow_up_of` 增加这些条目），不改目标任务的目标与验收；需要改时主会话另用 `task_update`（附用户来源）。

一条 follow-up 只能转一次；转成的任务之后被退回、取消或改号，follow-up 仍指向它（改号时跟随新编号）。

**驳回**：用户决定不做，或事项已在别处完成、被需求变更并入当前任务时，主会话 `follow_up_dismiss`，理由写明去向（例如“已并入 T270 revision 2”）。

**暂不处理**：用户决定先放着、以后再看时（例如 T258 发现的安全问题，T264 §2.9），主会话用 `follow_up_update` 记下用户原话与复查日期 `recheck_after`。条目保持 `open`，到期后重新出现在 `attention` 中，再问用户。

**防止变成垃圾桶**：只记录确实可能要做、并且能说清楚的事：每条都要有标题与说明，说明写到别人不读原报告也能接手的程度；不记录已经做完的事、本任务验收要求内的事（那些要在本任务完成）和泛泛的想法。主会话验收时逐条交给用户决定，`attention` 持续列出未决定或已到复查日期的条目，归档前必须处理完（见下）。

**与归档**：已验收任务的自动归档（T24）与已取消任务的归档（T26）要求没有 `open` 的 follow-up：归档的任务不可变（DN002 §8 第 5 条），所以 follow-up 先转为任务或驳回。等待用户决定期间任务留在看板上，`attention` 持续列出这些条目。

**与其他记录的边界**

| 记录 | 与 follow-up 的区别 |
| --- | --- |
| 需求变更（DN034 §1、§2） | 用户要求在**本任务**里做的事是需求变更（revision+1）；明确放到以后、或另起任务的才是 follow-up。之后若用户决定把某条 follow-up 并入本任务，登记需求变更并驳回该条（理由写明并入的 revision） |
| 未决事项（输入请求、主会话判断） | 阻断当前任务、需要现在回答的问题。follow-up 不阻断任务，也不需要现在回答；它不影响 G-SUBMIT、G-ACCEPT 与 G-USER |
| 评审中批准延后的阻断项（`review.defer_approved`） | 延后本身由主会话判断记录；被延后的修复工作由 worker 另记一条 `remaining` 的 follow-up，说明中引用评审轮次与意见 |
| 范围外发现 | 执行中发现的、不属于本任务范围的问题（例如别的模块的缺陷、文档错误），worker 不在本任务中修复，记为 `out_of_scope` 的 follow-up；需要主会话现在决定的跨任务事项（资源冲突、改动其他任务的范围）仍用 `question` |
| 产出（`output.registered`、`pr.registered`） | 已交付的成果。follow-up 是还没做的事，不是产出 |
| `task.note` 与进展记录（`worker.progress`） | 自由文本，没有编号与状态，不能转为任务；follow-up 是有编号、有状态、能转为任务的结构化记录 |
| worker 报告中的后续事项 | 报告给人读，follow-up 是权威清单：报告中符合上面定义的后续事项都要记成 follow-up，报告引用其编号（`F-…`），不再另外维护一份清单文件。没有验证或不能运行的项目与已知限制写进报告的“验证与限制”，不是 follow-up |
| 本任务自己的事 | 请用户验收或检查本任务、本任务自身的待办步骤（验收要求内的事、合并后等 CI 与 live 验证）、等待评审或反馈的状态，都在本任务内完成或等待，不记成 follow-up；没有发现具体问题的假设性想法也不记 |

**验收时**：主会话核验提交时读取任务的 follow-up（`task_read`），技术验收（T18）后告诉用户任务完成，同时列出 `open` 的 follow-up，问用户哪些转成任务、哪些驳回、哪些先保留；用户的决定按上文登记。用户暂不决定的条目保持 `open`。用户也可以在 Dashboard 中验收：「验收」打开的对话框列出全部 `open` 的 follow-up，用户逐条选转任务、驳回或暂不处理（可以都不选），每条可附备注；验收由 Dashboard 直接记下，选择与备注随后作为用户的一句话发给主会话（`via: dashboard`），主会话照上文登记，转任务按用户的长期偏好直接派发（DN024）。Dashboard 自己不记录 follow-up 的处理。

**展示**：`task_read` 返回任务的 `follow_ups`（全部条目）与 `follow_up_of`（本任务由哪些 follow-up 转来）；`attention` 的 `follow_ups` 列出 `open` 且没有复查日期或已到复查日期的条目（编号、任务、类别、严重度、标题）；Dashboard 页面的卡片显示 `open` 条目数，单任务视图列出全部条目、状态与转成的任务（DN036 §2）。

## 2. follow-up

follow-up（T270）：卡片（STATUS.html 与 Dashboard 应用都是）在有 `open` 的 follow-up 时显示“follow-up N”，Dashboard 应用中它链接到详细页的 follow-up 一节；由 follow-up 转来的任务在卡片上列出来源任务。筛选区的「follow-up」快捷项（见下方“顶部计数卡”）点击后只看有 `open` 条目的任务（包括已验收、已取消的卡片）。
