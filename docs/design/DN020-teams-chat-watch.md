# DN020 worker 的 Teams chat 监视

用户 2026-12-02 决定（T395）：worker 在等 Teams chat 中的回复时（例如在群里问了外部同事，等回复后再定方案），可以在例行表中挂一个监视项：例行会话按间隔看这个 chat 有没有别人发的新消息，有就给这个 worker 会话发一条消息，让它自己去读；worker 读后决定撤下监视项还是保留。与 `teams-replies`（DN019 §6）不同：消息不经主会话，例行会话也不读正文，只报告“有新消息”；判断全由 worker 做。worker 说明（DN012 §2）写明：在 Teams chat 中等别人回复、回复到了才能继续时挂监视项（挂上后可以结束这一轮等待，任务保持原状态；不要再自己设定时提醒）；收到通知后自己读这个 chat，回复满足了就撤下并继续，还要等后续回复就保留；不再需要时撤下。

**加入与撤下**（worker 工具，只对本任务）：

| 工具 | 输入 | 规则 |
| --- | --- | --- |
| `chat_watch_add` | `chat_id`（Teams chat ID）；`since`（可选，只看此后创建的消息，缺省为加入的时间）；`user_id`（可选，用户本人在 Teams 中的 ID）；`ignore_senders`（可选，另外要忽略的发送者 ID 列表）；`every_minutes`（可选，检查间隔，缺省 60）；`label`（可选，一行说明，如“等 InfinityDB setup 群的回复”） | 记录 `routine.watch_added`（监视项编号 `W-<任务>-<n>`、任务、attempt、上面各项、起始水位）。调用者必须是任务当前 attempt 绑定的 worker 会话（与其他 worker 工具相同）。拒绝：任务已验收、取消或归档（`task_closed`）；例行会话被配置关闭（`routine_disabled`：没有执行者，监视项不会运行）；本任务有效的监视项已达上限（`watch_limit`，每任务 3 个）；同一 chat 已有本任务有效的监视项（`watch_exists`，返回它的编号，需要改参数时先撤下再加）；间隔小于 `routine.interval_minutes` 或大于 1440（`invalid_interval`）；不知道用户本人的 Teams ID（`user_id_required`：没有给 `user_id`，账本中也没有登记过 Teams 卡片的发送者，DN014 §3） |
| `chat_watch_remove` | `watch_id`；`reason`（可选） | 记录 `routine.watch_removed`（`by: worker`）。只能撤下本任务的监视项；已失效或已撤下的拒绝（`watch_inactive`） |

忽略的发送者是用户本人（`user_id`，缺省取账本中最近一张 Teams 卡片登记的发送者）加上 `ignore_senders`：用户自己在 chat 里发的消息不算新消息。tsw 不在 chat 中发消息，所以没有 tsw 的出站消息要排除。

**有效与失效**：监视项在以下任一情况下失效，不再列入例行表，不另记事件（与 `teams-replies` 的任务移出相同，从账本算出）：任务进入 `accepted`、`cancelled` 或 `archived`；加入它的 attempt 不再是任务的当前 attempt，或阶段为 `replaced` / `closed`（attempt 结束）；worker 撤下。任务回到执行（退回、需求变更）而 attempt 不变时，没有撤下的监视项继续有效。`attention` 不为监视项报告事项；STATUS 页的任务卡片列出有效的监视项（编号、说明、chat、间隔、最近一次通知的时间）。

**例行表中的行**：每个有效、到期的监视项一行，`job_id` 为 `chat-watch`，`run` 为 `{job_id, watch_id}`。到期：例行会话缓存中这个监视项上次列出的时间（`cache/routine.json` 的 `watch_checked`）距现在不少于 `every_minutes` 减半个例行间隔（定时触发有先后，按整点间隔挂的项不会因差几秒推迟一个间隔）；没有记录时（新加入，或缓存丢失）立即到期。列出即记下时间，读取失败也等下一个间隔再读。缓存丢失只会多读一次。

**读取**（只列 ID、时间与发送者，不读正文）：

| 项目 | 内容 |
| --- | --- |
| 取数 | 与 `teams-replies` 相同的分页方式（DN019 §6“取数”）：从最新一页起，每页 20 条，按创建时间从新到旧，只取消息 ID、创建时间、发送者与消息类型；下一页以这一页最早消息的创建时间为界，由 tsw 写出参数，由 `routine_run` 的 `next` 串起来，读到哪一页记在缓存中（`watch_steps`）。没有正文一步。这一页是满页且最早的消息仍晚于水位时读下一页，最多 5 页；还没读到水位就停的，条数写“至少 N 条” |
| 新消息 | 创建时间晚于水位、消息类型为普通消息（系统事件如成员加入不算）、发送者不在忽略列表中的消息。只看创建时间：旧消息后来被编辑或加了表情回应不算新消息 |
| 核对 | 同 `teams-replies` 的列出核对：每条消息有 ID 与可读的创建时间且两者一致、条数与 `@odata.count` 一致；不一致按读取失败处理 |
| 结果与水位 | 读完（不再有 `next`）且有新消息时，`routine_run` 记录 `routine.watch_notified`：监视项编号、条数（读到上限时带 `at_least`）、最新一条的消息 ID 与创建时间（新的水位）、发送者 ID 列表、通知对象。水位只在这条事件中前进：同一批消息不重复通知；读取中断或失败时不记，下次从原水位重读。没有新消息时不记事件，`forward` 为空，不唤醒任何会话 |
| 通知 | `forward` 发给加入它的 worker 会话（attempt 绑定的会话，阶段为 `live` 或 `standby`）：“[TaskSteward chat-watch] <任务> 的监视项 <编号>（<说明>）：Teams chat <chat ID> 有 <N> 条他人的新消息（最新 <时间>，<发送者数> 位发送者），链接 <最新一条消息的 Teams 链接>。自己读取这个 chat（例如 WorkIQ fetch <路径>），决定撤下（`chat_watch_remove`）还是保留等后续回复。”这条消息以其他会话的消息到达 worker，不是用户的话，hook 不记成用户消息（CC-S2）。attempt 阶段为 `stopped`（任务暂停）时 worker 会话不能接收，改发给主会话（同一内容加“worker 会话已停止”），由主会话按 tsw-orchestrate skill 判断是否恢复任务；主会话也不在线（没有租约持有者）时不记录通知、水位不动，下次到期时重新读取，有人可通知时再通知 |
| 发送失败 | `forward` 同时给出 `fallback`：主会话（调度租约的持有者）与转达用的消息全文。执行者发给 worker 失败（会话不存在、宿主拒绝）时把 `fallback.message` 原样发给 `fallback.session_id`，不作判断；水位已前进，主会话收到后自己决定是否告诉 worker 或用户。没有主会话可发时 `fallback` 为空，结果仍在账本中 |
| 取数失败 | 按监视项计连续失败（缓存的 `watch_failures`，键为监视项编号），与 `teams-replies` 相同：连续 3 次时这次的 `forward` 告诉 worker 一次（同样带 `fallback`），恢复之前不再重复；`attention` 的 `routine` 列出 `fetch_failing`（带 `watch_id`） |

**上限与间隔**：每任务最多 3 个有效的监视项，间隔不小于例行会话的运行间隔（`routine.interval_minutes`，默认 10）、不大于 1440 分钟。这两个数是常量，不进配置；需要调整时改设计。

**执行者**：例行会话照旧不作判断：列出、取数、`routine_run`、按 `forward` 发送、失败时按 `fallback` 发送，都由 tsw 给出。Claude Code 的工具、路径与 auto 模式规则见 CC019 §2–§3。

兼容：新的事件类型只由新工具写入，旧账本不受影响；投影新增一张表，只由这些事件写入，旧投影仍然有效。`fallback` 自带做法（`do`，与 `disarm` 相同，DN019 §7）：本版本之前启动、会话开始时的说明里没有 `fallback` 的例行会话照着做；会话开始时的说明在下一次清空上下文后重新注入新版本。
