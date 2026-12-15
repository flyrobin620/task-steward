# DN011 角色与工具面

## 1. 角色解析

宿主为每个会话的 tsw MCP server 与宿主集成的检查进程提供该会话的会话 ID 与会话目录（Claude Code 的机制见 [CC011](claude-code/CC011-role-resolution.md)）。角色按会话 ID 解析，让每个会话拿到正确的角色、工具与上下文（DN008）：

- 会话 ID 等于某个已登记 attempt 绑定的会话 → 该 attempt 的 worker；该 attempt 已被替换或关闭时 → **已撤销**（revoked）：只暴露 `whoami`，宿主护栏拒绝写入与命令行，且永远不会因为目录在数据目录而回落成主会话；
- 会话目录是数据目录（`TSW_HOME`）且不是 worker → **主会话角色**。主会话角色可以使用只读工具（`inbox`、`attention`、`context_*` 等）以及租约工具（领取、让出、在用户确认后 `controller_takeover`）；派发、验收等写工具还要求该会话持有调度租约（G-LEASE）；
- 还没有绑定、但会话目录是某个 `starting` 且尚未绑定会话的 attempt 的执行目录 → **待绑定的 worker**：工具列表从一开始就按 worker 列出，除 `whoami` 外的调用一律以 `not_bound` 拒绝；宿主护栏拒绝它的编辑、命令行与建会话，`tsw` 命令行也按已绑定会话限制，直到主会话 `attempt_reconcile` 完成绑定。预启动（`attempt_start` 的 `prestart`）可以给出会话将要创建在的执行目录（不给时为 `work/<任务>/<attempt>`），之后派发沿用该目录；目录不存在时 `attempt_start`（预启动与派发都是）先创建它，宿主创建会话时目录一定已经存在。执行目录可以写成相对数据目录的路径。主会话只能在宿主返回会话 ID 之后才绑定，而新会话的 MCP server 在此之前就已列出工具，宿主可能不再重新获取列表（Claude Code 即如此，CC011），所以第一次列表就是 worker 的。
- 会话 ID 等于当前代次已绑定的例行会话（DN019）→ **例行会话角色**，只暴露例行工具；旧代次的例行会话 → 已撤销。会话目录是数据目录下的 `routine/`、例行会话正在启动且尚未绑定时，与待绑定的 worker 相同，工具列表从一开始就按例行会话列出；
- 其他 → 只暴露 `whoami` 和只读帮助。

会话启动时宿主集成先把会话登记为主会话角色或 worker（按会话 ID 与目录），再尝试领取租约（DN010 §4）；领取失败时该会话保持主会话角色、只读运行。

cwd 只作一致性校验：会话 ID 对应的执行目录与会话目录不一致时拒绝写工具。worker 绑定后 MCP server 通知客户端刷新工具列表。

角色只按会话解析：在已绑定数据目录的会话里（主会话、worker、已撤销），`tsw` 命令行只开放不需要声明角色的入口（`mcp`、`guard`、`review run`、`review status` 与只读命令；`restore`、`quiesce` 等维护命令由用户在会话外运行；`host render` 只开放给主会话，由它在用户明确确认后运行（主会话可以自我更新，DN015 §7，T282）；备份、审计、重建投影与导入经 MCP 工具开放给主会话，见 DN015 §7），`tsw tool run --role` 等写入口由 CLI 自己拒绝，提示改用 MCP。用户本人的入口（`task accept` / `reject` / `cancel`、`status serve`、`reviewer set`（DN041），以及不带 `--user-source` 的 `lease takeover`）在任何宿主会话中都拒绝运行，不看会话角色（DN021）。不在 prompt 中放 token 或 capability 文件路径：会话 ID 已足够区分角色。

## 2. 按角色的 MCP 工具

| 工具 | orchestrator | worker | 说明 |
| --- | --- | --- | --- |
| `whoami` | ✓ | ✓ | 角色、任务、attempt、可写路径 |
| `task_read` / `context_catalog` / `context_read` / `context_search` / `context_decisions` / `context_task` | ✓ | 可读全部任务（只读），brief 列出推荐读取集合（DN043 §3.2） | 任务卡片、原文、全文片段、用户决定、本任务过程 |
| `task_register` / `task_update` / `task_plan` | ✓ | — | T01–T06 |
| `task_summary` / `preference_record` / `preference_revoke` | ✓ | — | 写入任务卡片的关键词与摘要、记录（替代）与撤销用户的长期偏好（DN043 §2.1、DN044 §1、§1.2、DN007 §7） |
| `preference_sources` / `preference_candidates_record` | ✓ | 仅本任务，用户验收前 | 任务结束时搜集偏好候选：取本任务的用户原话与子代理说明（只读）、记录一次搜集与其中的候选（DN045）；不改变任务状态 |
| `preference_candidate_dismiss` | ✓ | — | 按用户原话拒绝一条偏好候选（DN045）；确认候选用 `preference_record` 的 `candidate` |
| `task_dispatch` / `attempt_bind` / `attempt_reconcile` | ✓ | — | T07–T10、T15 |
| `inbox` / `inbox_ack` | ✓ | — | 未处理 reportable 事件 |
| `feedback` / `pause` / `resume` / `request_input` / `resolve_input` | ✓ | `pause` 仅自身 | T02、T12、T14、T17、T19–T21 |
| `integrate` / `integration_withdraw` | ✓ | — | `verifying` 内部的集成事件 |
| `accept` / `user_accept` / `user_reject` / `archive` / `cancel` | ✓ | — | T18、T22–T26；`user_*` 必须附用户消息来源；用户也可以在会话外直接验收、退回、取消（DN021） |
| `pr_link` / `output_link` | ✓ | 登记草稿，主控核验 | PR 与产出登记 |
| `progress_note` | ✓ | ✓ | 不唤醒主会话 |
| `question` | — | ✓ | 跨任务事项交主会话判断（DN016 §1） |
| `present_question` | ✓ | — | 仅 `message_questions` 宿主：校验并返回供界面展示的问题与选项，不等待、不写账本（DN049 §9） |
| `ask_user` / `user_answer` / `input_handoff` | — | ✓ | 在本会话直接问用户（T11）、登记 hook 记录的用户答复（T12）、超时转交（DN016 §2–§3） |
| `requirement_change` | — | ✓ | 凭 hook 记录的、用户在本会话输入的消息登记需求变更（E07、T17、T28，必要时 T23；DN034 §2） |
| `handoff_resolve` / `input_relay` | ✓ | — | 对转交的会话内问题代为决定（T12）或转达给用户（DN016 §3） |
| `follow_up_record` / `follow_up_update` | ✓ | 仅本任务，用户验收前 | 记录与修改任务的 follow-up（DN036 §1）；不改变任务状态 |
| `follow_up_convert` / `follow_up_dismiss` | ✓ | — | 把 follow-up 转为新任务或并入已有任务、驳回 follow-up（DN036 §1） |
| `routine_start` / `routine_bind` / `routine_detached` / `routine_archived` | ✓ | — | 启动例行会话、绑定会话并记录它已从主会话名下分离（DN019 §8）；关闭后记录它已归档（DN019 §7） |
| `session_check` / `session_record` | ✓ | — | 验收、取消、派发后让 worker 会话的标题与归档跟上任务状态，改名尽力而为（DN037） |
| `channel_sent` | ✓ | — | 登记发出的 Teams 卡片，并把任务加入 Teams 例行项（DN014 §3） |
| `issue_claim` / `issue_handle` | ✓ | — | 以乐观锁在 GitHub issue 上发表认领评论、记录对新 issue 的处置（`task` / `ignored` / `waiting_user`）（DN050 §7–§8） |
| `chat_watch_add` / `chat_watch_remove` | — | 仅本任务 | 在例行表中为本任务挂上或撤下 Teams chat 监视项：有他人的新消息时例行会话通知本 worker 会话自己去读（DN020） |
| `routine_board` / `routine_run` / `routine_armed` / `routine_disarmed` | — | — | 只给例行会话：读取到期的例行项、运行例行项的脚本、登记定时任务的设定与删除（DN019） |
| `review_run` / `review_status` / `review_triage` / `review_decide` | — | ✓ | 异步启动、续查与处置（DN004 §3.4、§5） |
| `submit` | — | ✓ | T13，执行 G-SUBMIT 检查；worker 已合并时带合并记录（DN002 §3.6） |
| `report_back` | — | ✓ | `[report]` 回传 |
| `attention` | ✓ | — | 只读自检：缺证、过期问题、已停未收口、待预启动（`needs_prestart`，DN035）、会话的标题与归档待处置（`sessions`，DN037）、因仓库的 code 任务上限不能派发的任务（`code_cap`，DN040）、已转发尚未最终处置的 GitHub issue（`issues`，DN050 §8） |
| `operations_pending` / `operation_receipt` | ✓ | — | 委托操作的领取与回执（DN006 §4） |
| `input_triage` / `input_escalate` | ✓ | — | 主会话判断：回答、追加评审轮次、认定意见不成立、批准延后或交给人类（DN016） |
| `input_response` | 渠道回调 | — | 人类渠道写回答复，核实后生效 |
| `config_change` / `config_revert` / `config_show` / `config_history` | ✓ | — | 修改、回退与查看统一配置；权限类键须附用户原话（DN003 §7） |
| `home_backup` / `ledger_audit` / `ledger_rebuild` / `import_orchestrator_agent` | ✓ | — | 数据目录维护（DN015 §7）；正式导入须附用户原话 |

每个写工具都带 `command_id`（幂等）和 `expected_version`（乐观锁）。同一 ID 内容不同则拒绝。CLI `tsw <tool>` 与 MCP 共用同一实现，供人工排查使用。

### 2.1 状态机工具（v1 实现）

状态机层提供细粒度工具，每个工具对应 DN002 的一个或一组迁移，由同一个注册表同时供 CLI（`tsw tool run <name>`）与 MCP 使用；上表中更高层的工具由它们组合而成（例如 `review_run` = 调用评审器 + `review_start` / `review_complete` / `review_fail`；`inbox`、`attention`、`operations_*`、`report_back`、`input_response` 在宿主集成与会话适配器中实现）。

| 角色 | 工具 | 迁移 |
| --- | --- | --- |
| 主会话 | `task_register` `intake_question` `input_resolve` `task_plan` `task_update` `dependency_rebind` `stale_keep` | T01–T05、T12、需求变更、依赖重绑定、stale 保留 |
| 主会话 | `task_dispatch` `attempt_start` `attempt_reconcile` `attempt_deliver` `attempt_continue` `attempt_update` | T07–T09、T15、预启动、对账与迟到会话 |
| 主会话 | `task_pause` `task_resume` `judge` `feedback` `integrate` `output_link` `task_accept` | T10、T11、T14、T17–T21、T27、主会话判断 |
| 主会话 | `user_accept` `user_reject` `task_cancel` `task_archive` `dependency_invalidate` `resource_release` `sync` | T16、T22–T26、依赖传播 |
| 主会话 | `config_change` `config_revert` | 修改与回退统一配置（DN003 §7），不改变任务状态 |
| worker | `progress_note` `question` `ask_user` `user_answer` `input_handoff` `requirement_change` `review_start` `review_fail` `review_complete` `review_triage` `review_decide` `review_exhausted` `self_check_failed` `submit` `task_pause`（仅 T14）`output_link` `follow_up_record` `follow_up_update` `chat_watch_add` `chat_watch_remove` | E01–E07、T11、T12、T13、T14；本会话中的需求变更（T17、T28，必要时 T23）；chat 监视项（DN020，不改变任务状态） |
| 主会话 | `handoff_resolve` `input_relay` | 转交后的 T12 与转达（DN016 §3） |
| 主会话 | `follow_up_record` `follow_up_update` `follow_up_convert` `follow_up_dismiss` | follow-up 的记录、修改、转为任务（含 T01）与驳回（DN036 §1） |
| 主会话 | `routine_start` `routine_bind` `routine_detached` `routine_archived` `channel_sent` `issue_claim` `issue_handle` | 启动、绑定、分离、归档例行会话；登记 Teams 卡片（DN014 §3、DN019）；认领与处置 GitHub issue（DN050） |
| 主会话 | `session_check` `session_record` | worker 会话的标题与归档：比较当前标题、记录改名与归档回执（DN037），不改变任务状态 |
| 例行会话 | `routine_board` `routine_run` `routine_armed` `routine_disarmed` | 运行例行表：转交到期问题（`by: system`）、取出 Teams 答复转给主会话、chat 监视项有新消息时通知挂它的 worker、定时任务的设定、续期与关闭后的删除（DN019） |

主会话的写工具都要求持有调度租约（G-LEASE）；worker 工具要求调用者就是该任务当前 attempt 绑定的会话；例行工具要求调用者就是当前代次绑定的例行会话。

## 3. 宿主集成的检查点

宿主集成在会话生命周期的几个时点运行 tsw：会话开始（识别角色、领取租约、注入上下文）、动作之前（DN008 的护栏）、用户消息到达（记录会话内答复、检测 `[report]`；主会话记下这一轮是不是用户本人的 turn）、一轮结束（有未处理的回传、评审未完成或 worker 会话的标题与归档待处置时提醒一次；用户 turn 结束时还有待预启动的任务也提醒一次，因为只有用户 turn 能创建会话）。这些都是确定性的防错护栏，不是安全边界（DN008）。Claude Code 的 hooks 见 [CC012 §2](claude-code/CC012-host-integration-and-hooks.md) 与 [CC008](claude-code/CC008-guardrails.md)。
