# CC019 Claude Code 上的例行会话

DN019 在 Claude app 上的做法。Claude app 托管的会话不能由 tsw 进程唤醒，所以例行表的执行者是一个子会话：`claude-app` 声明 `timer`，会话内定时任务（`CronCreate`）由 app 在会话进程中执行，只在 app 打开时运行。

## 1. 启动

主会话在用户第一次要求执行待办的那一轮（用户本人的 turn，CC010 §3）启动：

1. `routine_start` 返回会话名 `routine-g<K>`、执行目录（数据目录下的 `routine/`，磁盘上的实际写法）与 `start_session` 参数：`initiation: user_asked`、`context: fresh`、`use_worktree: false`、`roles.routine` 的 `model` / `effort`，以及按 CC013 映射为宿主名称的权限模式（事件中的 `host_permission_mode`）；`prompt` 只写短指令（“你是 TaskSteward 的例行会话。调用 `whoami`，再调用 `routine_board`，逐行执行。”），`background` 写明例行会话的职责（≥80 字）。
2. 主会话调用 `start_session`，再用返回的会话 ID 调用 `routine_bind`。结果未知时按会话名用 `list_sessions {linked:true}` 对账。
3. `claude-app` 声明 `detach`，`routine_start` 返回 `detach: true`：主会话随即调用 `mcp__ccd_session_mgmt__detach_session(session_id)`，成功后 `routine_detached`（`generation`），再用 `SendMessage` 告诉例行会话“已绑定，调用 routine_board 开始”。原因：app 在主会话启动的会话（linked side session）每结束一轮、主会话空闲时，都用 side-sessions-event 继续主会话一轮（`start_session` 的 `wake_when_done` 说明：“whether or not this is set”），不区分这一轮是不是定时任务触发、有没有转发内容；`detach_session` 的说明：“it stops nesting under the session that started it, is no longer archived with it, and that session is no longer told when its turns end”。分离后：
   - 例行会话转发用的 `send_message` 按会话 ID 发给主会话，与是否 linked 无关；主会话也按会话 ID 给它发消息（`stale` 时）。
   - 它不再出现在主会话的 `list_sessions {linked:true}` 与 linked 列表中，按会话名对账只在分离之前进行。
   - 主会话被归档时不再连带归档它；它继续把结果转给下一个持有调度租约的主会话。关闭例行会话（`routine.enabled=false`）时先让它删除自己的定时任务、再由主会话归档它（§5）；`archive_session` 对非本会话启动的会话可能要用户确认（auto 模式由分类器判断）。
   - `detach_session` 不能撤销，没有确认卡片，不受派发窗口限制（不创建会话）。分离失败或没有记录时 `attention` 的 `routine` 为 `attached`，主会话的 Stop hook 在任何一轮提醒补做；本版本之前启动的例行会话也这样迁移。
4. 新目录第一次使用时 app 要求用户确认信任，确认只能在用户看着主会话时弹出（CC010 §2），所以启动只在用户 turn 中进行。

数据目录的 `CLAUDE.md` 与 `tsw-orchestrate` skill 也会被 `routine/` 中的会话读到；二者已写明角色不是 orchestrator 时忽略（CC012 §1）。例行会话的指令由 SessionStart hook 注入（CC012 §2）。

## 2. 每次运行

定时提示（由 `routine_board` 的 `arm` 动作给出）：`<scheduled-task>调用 routine_board，逐行执行例行项，原样转发结果；没有例行项就结束这一轮。</scheduled-task>`。提示自身就足够完成一次运行，所以清空上下文后定时任务继续有效时，下一次运行不需要任何记忆。

| 例行表给出的内容 | 例行会话调用的工具 |
| --- | --- |
| 例行项没有 `fetch` | `routine_run`，参数为该行的 `run`（没有时为 `job_id`） |
| 例行项的 `fetch` 为 `teams.read_chat`（列出） | `mcp__workiq__fetch`，`entityUrls` 为 `fetch.arguments` 给出的一个路径（`/me/chats/<chat>/messages?$top=10&$orderby=createdDateTime+desc&$select=id,createdDateTime,lastModifiedDateTime`：只取消息 ID、创建时间与最后修改时间，按创建时间从新到旧；Graph 默认按最后修改时间排序，后来编辑过的旧消息会排在前面、让读取提前结束），然后用该行的 `run`（`job_id` 与 `chat_id`）调用 `routine_run`，不传 `fetched`：取到的结果由 tsw 的 PostToolUse hook 记下（见下）。返回值形如 `{"results": [{"data": <这一页>, "statusCode": …}]}`，这一页的 `value` 是消息（新的在前），`@odata.count` 是条数；脚本也仍接受带正文的整页与 `mcp__teams__ListChatMessages` 的返回（JSON 后接一行 `CorrelationId: …`） |
| `routine_run` 返回 `next` | 按 `next.tool` 与 `next.arguments` 取数，再用 `next.run` 调用 `routine_run`；直到不再返回 `next`。`next` 有两种，执行者不需要区分：**正文**的 `entityUrls` 是这一页每条候选消息一个路径 `/me/chats/<chat>/messages/<id>?$select=id,from,body`，一次取完；**下一页的列出**在第一页的路径上加 `&$filter=createdDateTime+lt+<上一页最早消息的创建时间>`，不用 Graph 的 `@odata.nextLink`。读到哪一页、哪一步由 tsw 记在 `cache/routine.json`（`teams_steps`），`routine_board` 每次运行从第一页重新开始；读过正文、没有转出的消息记在同一文件的 `teams_checked`（按 chat：判定依据 `basis` 与每条消息的创建时间、最后修改时间），之后列出时不再是候选（DN019 §6，T293）。`fetch.pages` 已弃用，只给 T243 a2 之前启动的例行会话用 |
| `fetch` 的工具报错或返回错误 | 照样调用 `routine_run`，`fetched` 为工具返回的原文（行中的 `fetch.on_error` 也这样写）；连续失败的计数与通知由 tsw 完成（DN019 §6） |
| 例行项的 `fetch` 为 `teams.list_chat`（`chat-watch`，DN020） | `mcp__workiq__fetch`，`entityUrls` 为 `fetch.arguments` 给出的一个路径（`/me/chats/<chat>/messages?$top=20&$orderby=createdDateTime+desc&$select=id,createdDateTime,from,messageType`：只取消息 ID、创建时间、发送者与消息类型，不取正文），然后用该行的 `run`（`job_id` 与 `watch_id`）调用 `routine_run`，不传 `fetched`；`next` 的下一页同 `teams-replies` 加 `&$filter=createdDateTime+lt+<时间>`。读到哪一页记在 `cache/routine.json` 的 `watch_steps`，每个监视项上次列出的时间记在 `watch_checked` |
| `routine_run` 返回非空的 `forward` | `mcp__ccd_session_mgmt__send_message`，`session_id` 为 `forward` 中的会话 ID（主会话；`chat-watch` 的通知为挂它的 worker 会话），正文原样。`forward` 带 `fallback` 时，发送失败（工具报错、会话不存在、被拒）就按 `fallback.do`：把 `fallback.message` 原样发给 `fallback.session_id`（主会话），不作判断 |
| 维护动作 `arm` | 有旧任务引用时先 `CronDelete`；再 `CronCreate`（`recurring: true`，`durable: false`，`cron` 与 `prompt` 原样）；然后 `routine_armed` 登记返回的任务引用 |
| 维护动作 `disarm`（只在关闭例行会话后出现，此时不列出例行项） | `CronDelete`（`job_ref`）；然后 `routine_disarmed` 登记（`job_ref`，`result` 为 `CronDelete` 返回的原文；任务已不存在或删除失败时同样登记，例行会话不判断）。tsw 只把“Cancelled job <job_ref>.”（T345 实测的确认文字）当作删除成功，其他原文保留定时任务的登记（DN019 §7）；结果的 `forward.send` 为 true 时把 `message` 原样发给 `session_id`（主会话）。维护项自带这段做法（`do`），本版本之前启动、会话开始时的说明里没有 `disarm` 的例行会话照着做 |
| 维护动作 `clear_context` | 本轮最后调用 `mcp__ccd_session_mgmt__clear_session(session_id="self")`：app 在这一轮结束、会话空闲后清空 |

WorkIQ 的读取方式（T286 在用户的自聊上实测）：列出与单条读取都遵守 `$select`，只返回选定的字段；列出支持 `$filter=createdDateTime lt <时间>`（与 `$orderby=createdDateTime desc` 同用），`gt` 与 `lt` 用 `and` 组合时报错，所以读取窗口的起点仍由 tsw 按每页最早的消息判断；`entityUrls` 中的多个路径一次取完，结果按路径的顺序放在 `results` 中，各带自己的 `statusCode`。

取数结果的交接（T286）：插件的 PostToolUse hook（matcher `mcp__workiq__fetch`）在例行会话中把工具结果（`tool_response` 中的文字）按 `entityUrls` 记进 `cache/routine-fetch.json`（只保留最近几次），并提示“直接用 run 调用 routine_run，不用传 fetched”；`routine_run` 按这一步的取数参数取出记下的结果，用过即删；`routine_board` 开始新一次运行时清空这个文件，中断的运行留下的结果不会顶替之后同一路径的取数。其他会话（主会话自己读全文时）不记。live 中已用同样的 hook 读到 `mcp__workiq__create_entity` 的 `tool_response`（T256 的 routine-e2e 检查 C）。没有记下的结果时（插件还没更新），`routine_run` 用执行者给的 `fetched`；两者都没有时这一步按读取失败计。

tsw 核对取到的内容（DN019 §6 的“核对”）：列出的每条消息的 ID 必须等于创建时间的毫秒数、条数等于 `@odata.count`；取回正文的 `id` 必须恰好是请求的候选（HTTP 404 的不再是候选）。核对失败时 `routine_run` 不返回 `next`，计入连续读取失败。例行会话的 SessionStart 说明写明取数后用 `run` 调用 `routine_run`、不转抄；本版本之前启动的例行会话仍按旧说明传 `fetched`，hook 已记下时 tsw 不用它。

间隔 N 分钟的 cron 表达式：N 整除 60 时为 `*/N * * * *`，N 为 60 的倍数时为 `0 */(N/60) * * *`（DN003 §3.1b）。`CronCreate` 的循环任务 7 天后到期，所以 `routine.renew_after_days` 默认 6。

转发的消息以 `<cross-session-message` 到达主会话，不是用户本人的 turn（CC008 的 CC-S6）；到达 worker 时也不会被记成用户答复（CC-S2）。

## 3. 宿主侧护栏与允许规则

例行会话角色见 CC011；hooks 对它执行 CC008 的 CC-B8、CC-B10（已撤销、待绑定）与 CC-B11（不编辑、不运行命令、不建会话）。与 worker 的执行目录一样，`routine/` 不带权限规则（带规则的目录会再次要求信任，决定 0003）：例行会话的定时任务、取数、转发与清空上下文由用户设置中的 auto 模式规则“TaskSteward Routine”放行（`tsw host install-hint` 给出，CC008 §6；T395 起规则也覆盖读取 worker 挂的监视项所在的 chat（只列 ID、时间、发送者与类型）和把 tsw 生成的通知发给挂它的 worker 会话，用户设置中的旧规则需按 `tsw host install-hint` 更新；没有更新时分类器可能拒绝发给 worker，例行会话按 `fallback` 改发主会话），创建它的 `start_session`、随后的 `detach_session` 与停掉定时任务后的 `archive_session`（§5）由“TaskSteward Worker Dispatch”覆盖；“TaskSteward Routine”也覆盖 `disarm` 的 `CronDelete`。

## 4. 待验证（T243、T250 live）

| 编号 | 假设 | 不成立时 |
| --- | --- | --- |
| R1 | 由定时任务触发的一轮结束时，app 不用 `side-sessions-event` 唤醒主会话（只在子会话的第一轮或主会话发起的一轮结束时唤醒） | **不成立**（T250）：T243 live 自己的 hook 记录显示例行会话每轮结束（包括空跑）都唤醒主会话，当时的检查 O 只取操作者观察而漏判。已改为启动后 `detach_session`（§1），live 检查改为从 hook 记录判定（R5） |
| R2 | `clear_session("self")` 之后，会话内的定时任务仍然有效 | 清空后定时任务失效，按恢复规则（DN019 §7）由主会话发消息让例行会话重新设定；或把 `context_reset_hours` 设得很大，只依赖宿主的自动压缩 |
| R3 | 例行会话能按会话 ID 给主会话发消息 | 改用 `SendMessage`（`to` 为 `local_…` 会话 ID） |
| R4 | `SendMessageToSelf` 返回消息 ID、chat ID 与发送者 ID；`ListChatMessages` 能读回用户在自聊中的消息与发送者 | 发送者取自读回的卡片消息。T253 起改用 WorkIQ（CC014 §2）：`create_entity` 返回创建的消息（`id`、`chatId`、`from.user.id`），`fetch` 读回自聊中的消息与发送者（T253 主会话实测） |
| R5 | 分离后例行会话空跑结束时主会话不再收到 side-sessions-event；例行会话的转发仍以 `<cross-session-message` 送达主会话，没有确认卡片（T250 live routine-e2e 的检查 W，从主会话的 hook 记录判定） | 转发改用 `SendMessage`（`to` 为主会话 ID）；仍需确认时把放行写进 auto 规则 |
| R6 | 分离后的例行会话删除定时任务后，主会话的 `archive_session` 放行（T345 的探测只实测了未分离的会话） | **成立**（T345 host-e2e，2026-11-24）：分离的例行会话收到“运行 routine_board”后 `CronDelete`（“Cancelled job …”）并 `routine_disarmed`，转来的消息唤醒主会话，主会话 `archive_session` 放行并 `routine_archived`，`get_session` 读回 `isArchived: true` |

## 5. 停止与归档（T345）

例行会话带着会话内的循环定时任务时，app 认为它仍有后台工作：`archive_session` 返回“still has live work (an agent run, a Remote Control client, a queued message or a background task)… they can also archive it from the sidebar”，空闲时 `stop_session` 也没有可停的（T332、T340 的 live）。

实测（T345，2026-11-23，auto 模式；探测会话由测试会话启动、未分离）：探测会话 `CronCreate`（`recurring: true`、`durable: false`）后，`archive_session` 被拒，原因同上；它 `CronDelete` 该任务（`CronList` 为空）后，同一个 `archive_session` 放行。分离（`detach_session`）后的例行会话同样放行（T345 host-e2e 收尾实测，§4 的 R6）。

所以关闭例行会话按 DN019 §7 先停后归档，每一步都由 tsw 给出：

1. 主会话：`attention` 的 `routine` 为 `retiring`、`step` 为 `disarm` 时，`send_message` 给例行会话（`session_id`）“运行 routine_board”。
2. 例行会话：`routine_board` 返回 `enabled: false`、没有例行项、维护动作 `disarm`（`job_ref`）；`CronDelete` → `routine_disarmed` → 把结果中的消息转给主会话。
3. 主会话：收到消息后，`attention` 仍为 `retiring`、`step` 为 `archive` 且代次相同时（消息可能晚到，用户可能已重新打开例行会话；重新打开后 tsw 也不再转发这条消息）`archive_session(session_id, reason)`，成功后 `routine_archived`（`generation`，`result` 为返回原文）。仍被拒时告诉用户在侧栏归档，用户归档后用 `get_session` 读回，同样 `routine_archived`（`note` 写明）。

主会话的 Stop hook 在任何一轮提醒 `retiring` 的下一步（发消息与归档都不创建会话，不受派发窗口限制）。live 场景收尾用同一条路径：`tools/live.py <场景> retire-routine <runId>` 在隔离数据目录中关闭例行会话并给出例行会话的 ID，运行 live 的会话按第 1 步发消息，隔离的主会话按第 3 步归档；`--wait` 等到 `routine.archived`（超时时由运行 live 的会话自己归档并登记），用户不必在侧栏操作。
