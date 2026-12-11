# DN038 备用会话池

用户 2026-11-26 要求（T363）：“tsw准备空session备用，dashboard可以起新session，workdeck进来的对话如果要起新session就用这些备用session，平时app里对话不用”；目标工作流是“workdeck可以创建session，可以跟session对话，全程不需要我登录devbox”（M-T360-9）。2026-11-29 用户修订（M-T363-9）：Dashboard 的“新建”是“可以新建一个task，正常走tsw的各种state machine和流程的”，不是普通对话（M-T363-10：“确认，不保留对话”）；并且“备用对话池应当可以也由主会话使用创建新task，如果当前turn不是用户的（比如是workdeck发过来的）但是又需要新建task”（M-T363-11）。

起因：Claude 桌面 app 只在用户亲手输入的一轮中允许 `start_session`（G-WINDOW，CC010 §3），由 workdeck 消息开始的一轮里 `start_session` 被拒绝（T360 E-C4），所以用户只在手机上经 workdeck 与主会话对话时，需要新会话的任务停在“待启动”（DN002 §9）。预启动（DN035）只为已登记的任务备好会话。**备用会话**不绑定任务：在用户亲手输入的一轮中预先建好，在自己的空目录中等待；之后在不能新建会话的一轮中被主会话认领，移到任务的目录当 worker；用户在 workdeck 中直接给它发消息时，它成为用户的对话。

前提：worker 的会话适配器声明 `move_into_dir`（会话能自己移到另一个目录）。没有这项能力的宿主没有备用会话池：`scheduling.spare.enabled` 为 true 时 `scheduling.spare.count` 须为 0（配置校验，DN049 §3.7）。

**备用会话与待命会话**

| | 待命会话（DN035） | 备用会话（本节） |
| --- | --- | --- |
| 绑定 | 建时绑定一个任务的 attempt | 不绑定，认领时才决定用途 |
| 会话目录 | 该 attempt 的执行目录或仓库 worktree | 等待时为自己的空目录 `spares/S<n>`；派给任务时由它自己建好任务的 worktree 或执行目录，再移过去 |
| 补充 | 用户的 turn 中，为 `needs_prestart` 中的任务 | 用户的 turn 中，补到 `scheduling.spare.count` 个 |
| 使用 | 派发时投递任务书 | 不能新建会话的一轮中派发任务（包括这一轮中新受理的任务，例如 workdeck 消息或 Dashboard「新建任务」交给主会话的请求）；用户在 workdeck 中直接给它发消息 |
| 标题 | `[待命] <基准>` | `[备用] S<n>` |

**目录：在空目录中等待，认领时移过去**

- 等待：每个备用会话建在数据目录下自己的空目录 `spares/S<n>/` 中（`spare_start` 创建）。一个会话一个目录：app 不移动与另一个会话共用目录的会话（T360 静态分析）。`spares/` 在已信任的数据目录之下、不是 git 仓库，建会话时不弹信任确认（CC010 §2）。
- 移动：app 的 `change_directory` 能把已有的会话移到另一个目录。移过去后，那个目录的项目设置（权限规则、hooks）、项目 MCP、项目 skill 与 `CLAUDE.md`、`CLAUDE.local.md` 都从新目录读取，与在那里新建的会话相同（T363 实测，CC038）。在非用户的一轮中，auto 模式只放行移到**本会话自己**用 `git worktree add` 或 `mkdir` 建出的目录，移到别人建的目录被拒（T363 实测；T360 E-C3）。所以派给任务时，由备用会话自己建任务的 worktree（仓库任务，`<执行目录>/<仓库 id>`）或会话目录（其他任务：执行目录下以它的编号命名的子目录 `<执行目录>/S<n>`；执行目录本身在派发时已由 tsw 建好，不是会话建的），再移过去；tsw 给出要运行的命令与路径，不预先建这个目录。不需要改用户设置。
- 生效时机：移动在这一轮结束、会话空闲（没有排队的消息）之后才生效，紧跟着排队的消息仍在原目录运行（T363 实测）。所以派给任务分两轮：第一轮建目录、移动并通知主会话；第二轮由主会话的“开始”消息开始，这时会话已在任务目录中，与新建的 worker 会话没有区别。
- 执行目录照旧：执行目录（`work/<任务>/<attempt>`）、worktree 的分支与基线、任务书、报告草稿与可写路径都与新建会话时相同（CC006 §3.3）。
- 不能用备用会话的情形：要进入的目录已经存在（接手原 attempt 的执行目录，DN002 §5.4；或主会话给出的 `workdir` 已存在），会话不能移到不是它自己建的目录（拒绝，`spare_dir_exists`）。这时任务留在“待启动”，等用户的 turn 新建会话，或主会话给出新的执行目录（不接手原现场）。
- 作为对话时不移动：会话留在自己的空目录中；用户要它在某个仓库中工作时，它同样可以自己建 worktree 再移过去。

其他做法（建在执行目录的根、按仓库预建、加允许规则、计划任务启动器）见附录 A。

**认领后的身份与可写路径**

| 阶段 | `whoami` 的角色 | 可写路径 | hooks |
| --- | --- | --- | --- |
| 建立中 | `none`，`pending: true`，`pending_role: spare` | 无 | 不注入 |
| 未认领 | `spare`（附编号） | 无：编辑类工具与命令被拒绝，只能 `whoami` 与只读 | SessionStart 提示“备用会话，等第一条消息” |
| 派给任务 | `worker`（该 attempt） | 与新建会话的 worker 相同：执行目录（含 worktree）与 `work/<任务>/<attempt>` | 照常。tsw 的 MCP server 不随移动重启，它的目录仍是 `spares/S<n>`（T363 实测）：身份按会话 ID 识别，不受影响；目录一致性（`cwd_consistent`）对这样的 attempt 也接受它的备用目录。移动之前的第一轮里会话还在备用目录，写入照样只限可写路径 |
| 用户的对话 | `none`（附编号与 `claimed_as: chat`） | tsw 不限制，与用户自己打开的、不属于 tsw 的会话相同 | 不记录消息，不按角色注入 |

一个备用会话只认领一次：派给任务后按 attempt 的规则（DN002 §5.4、DN037）走到底；作为对话之后就是用户的普通会话，tsw 不再派它做任务，也不归档它。

**主会话的子会话**（用户 2026-11-26 确认设计时的条件：“确认这个会话被使用以后，可以正常的成为（或者本来就是）orchestrator的子会话就可以”，M-T363-6）：备用会话由主会话在用户的 turn 中用 `start_session` 建立，本来就是主会话的子会话：在它的 `list_sessions {linked: true}` 中，侧栏挂在它名下。派给任务后与新建的 worker 完全相同（唤醒主会话、续用、停止、改名与归档）；作为对话时也仍是它的子会话，它结束一轮时宿主给主会话的通知不需要处理（主会话按会话 ID 认出它是对话，不回复、不转达）。与 worker 一样，主会话交接（DN010 §4）后它们仍挂在原主会话名下，由新的持租主会话按会话 ID 联系。

**补充：只在用户亲手输入的一轮**

- 池的目标大小 `scheduling.spare.count`（默认 2）。`scheduling.spare.enabled`（默认 `true`）为 `false` 时不补充，可用的备用会话随即退役（见下文“过期与回收”）。
- `attention` 的 `spares` 给出：目标大小、可用的备用会话（编号、会话、建立时间、是否在运行、宿主中的情形 `host`）、待核对的会话（`verify`，见下文“进程停了、已归档或已删除”）、要补充的个数（`needs`）与要退役的会话（`retire`）。
- 每个用户的 turn 结束前，主会话在预启动之后补到目标大小：`spare_start`（`user_turn: true`）创建空目录 `spares/S<n>`，记录 `spare.start_requested`（编号 `S<n>` 递增，会话名 `spare-s<n>`，目录，标题，prompt），再 `start_session`（`roles.worker` 的模型、强度与权限模式，`cwd` 为该目录，`use_worktree: false`，`name` 与 `title` 用返回值），之后 `spare_reconcile`（`created` 与会话 ID，或 `not_created`）。结果未知时按会话名对账，不再次创建（与 DN002 §5.3 相同）。主会话的 Stop hook 在用户的 turn 结束前 `needs` 不为 0 时提醒一次（与 `needs_prestart` 合在同一条提示里）；非用户的一轮不提醒；刚安装、还没有任何任务有会话、池也从没有过会话时不提醒（不为还没用上 tsw 的用户建会话）。
- 备用会话的 prompt 由 tsw 生成：它是 TaskSteward 的备用会话 S<n>；现在只回复“备用会话就绪”，然后结束这一轮；之后的第一条消息决定用途：主会话发来的、以 `[TaskSteward 派发]` 开头的消息派它做任务，照消息做；其他消息就是用户要和它对话：先用 `set_session_title` 把本会话的标题改成这条消息的简短概括（至多 30 字），再照常回答（会话给自己改标题已实测可行）。worker 说明不放进备用会话的 prompt（会话可能永远不当 worker）；派发后 worker 的 hook 发现会话没有附上说明，照常提示完整重读副本（CC012 §2）。

**何时使用：只在不能新建会话的一轮**

| 场合 | 需要新会话时 |
| --- | --- |
| 用户在 app 中亲手输入开始的一轮（满足 G-WINDOW） | 照旧 `start_session` 新建，**不用备用会话**：`attempt_start` 带 `spare` 而 `user_turn` 为 `true` 时拒绝（`spare_in_user_turn`） |
| workdeck 消息、Dashboard「新建任务」的请求、其他会话的消息、app 唤醒、例行会话转来的事项开始的一轮 | 派发已有的任务与这一轮中新受理的任务都一样（M-T363-11）：有待命会话先用待命会话（DN035）；否则认领一个备用会话；都没有时任务留在“待启动”，回复中告诉用户备用会话已用完，在 app 中说一句话才能补充 |
| 用户在 workdeck 门户（或 app 侧栏）中直接给一个未认领的备用会话发消息 | 这个会话成为用户的对话（hook 记录认领） |

派给任务（主会话，在任何一轮都可以：不创建会话，所以不受 G-WINDOW 约束）：

1. `task_dispatch` 带 `spare: true`（T07）：不受 G-WINDOW 约束，但要有可认领的备用会话（在运行或核对过仍在、没有过期；没有时拒绝 `no_spare`，不记录事件，任务留在“待启动”；还有待核对的会话时结果列出它们的编号 `unverified`，主会话核对后再派发）。
2. `attempt_start`（`purpose: dispatch`，`user_turn: false`，`spare: "auto"` 或指定编号）：tsw 选一个可认领的备用会话（在运行的优先，其次是核对过仍在的，各自按最新建立的优先；指定编号的也要是这两种之一），核对要进入的目录还不存在，按 CC006 §3.3 算出 worktree 的路径、分支与基线（先 `git fetch`；不建 worktree，也不建执行目录），写任务书，在同一批事件中记录 `attempt.start_requested`（带 `spare`、会话名为该会话的会话名、要由会话建的目录与命令）与 `spare.claimed`（`as: task`，任务与 attempt）。返回该会话的 ID、认领消息、基准标题与它是否在运行（`running`）。派发之后才发现不能认领时（这期间被用户直接发消息认领为对话、过期、不在运行也没有核对过，或要进入的目录已存在），不拒绝，而是记录 `attempt.dispatch_abandoned`（T09，附原因）：任务回到 `ready`、释放名额与资源、列入“待启动”，结果写明 `abandoned` 与原因，不会停在 `dispatching`。
3. `running` 为 `false` 时（进程停了，认领消息会唤醒它），主会话先 `get_session` 再看一次：已归档或找不到时 `attempt_reconcile`（`not_created`，同时记 `spare.lost`，任务经 T09 回到 `ready`），可以再认领下一个。否则主会话 `attempt_reconcile`（`outcome: created`，`session_ref` 为该会话，`brief_delivered: true`）完成绑定（T08），再用 `SendMessage` 发认领消息（tsw 生成，原样发送）：“[TaskSteward 派发] 你是任务 <任务> 的 worker（attempt <attempt>）。这一轮只做三步：① 运行 `git -C <检出> worktree add <路径> -b <分支> <基线>`（其他任务为 `mkdir -p <执行目录>`）；② 调用 `change_directory` 移到 <路径>；③ 调用 tsw 的 `spare_moved`，按返回的 `wake` 给主会话发消息，然后结束这一轮。下一条消息开始时你已在任务目录中：先完整阅读 <数据目录>/roles/worker.md，再调用 whoami，按任务书 runs/<任务>/<attempt>/brief.md 执行。”先绑定再发消息，所以会话收到消息时 `whoami` 已是 worker。
4. `spare_moved`（worker）核对目录已建好（仓库任务：是所配置仓库的 worktree、在给定的分支上），记录 `spare.moved`（事件带开始消息），返回唤醒主会话的 `wake`；第 ① 或 ② 步失败或被拒时带 `outcome: failed` 与原文，同样唤醒主会话。`spare.moved` 不论配置都进入主会话的 inbox，主会话发完开始消息（或处理完失败）后 `inbox_ack`：没有主会话持有租约、唤醒没有发出时，接手的主会话也能从 inbox 处理。同一 `command_id` 的重试（`spare_start`、带 `spare` 的 `attempt_start`、`spare_moved`）从事件中返回原来的创建参数、认领消息与开始消息。
5. 主会话收到后发“开始”消息：“[TaskSteward] 开始：按任务书 runs/<任务>/<attempt>/brief.md 执行。”。这时会话已空闲、移动已生效。万一消息在移动生效之前到达（会话目录仍是备用目录），worker 的 UserPromptSubmit hook 提示“目录还没移过去：直接结束这一轮，再调用 `spare_moved`”，主会话收到后再发一次。
6. 失败：第 ①、② 步失败或会话已不在（发送失败）时，主会话按 DN002 §9“worker 子会话被归档或删除”处理（`attempt_update` 记 `lost`，T15）；已建出的 worktree 留在执行目录中，之后的 attempt 按 DN002 §5.4 接手（由用户的 turn 新建会话）。绑定之前发现会话已不在时，`attempt_reconcile`（`not_created`）同时记 `spare.lost`。
7. 标题：`attempt.start_requested` 记下的创建时标题是备用会话的标题 `[备用] S<n>`，应有的标题是基准标题，DN037 的 `attention.sessions` 随即列出改名，主会话同一轮执行（改名尽力而为，用户改过的标题也改，DN037）。

Dashboard「新建任务」（界面见 DN026）：用户在 Dashboard 中写下一个任务请求，它交给主会话，按正常的 tsw 流程成为任务。Dashboard 不认领备用会话，也不记账。

1. Dashboard 把用户在页面上确认的话投递到主会话（持有或最后持有调度租约的会话）的 inbox：第一行是标记 `[TaskSteward Dashboard 新建任务 <command_id>]`，第二行起是原话，发送者 `tsw-dashboard`（与答复问题相同的写法，CC018 §1）。没有主会话或它不在运行时不投递，页面写明原因。
2. 主会话把它当作用户在主会话中说的话（DN018 §4 第 3 条）：是不是用户的话按宿主写下的来源判断（不带其他会话的包装，与 workdeck 相同），标记只说明这是 Dashboard 的新建任务请求；其他会话发来的带同样标记的消息不是用户的话。主会话按 `tsw-orchestrate` 受理：目标的“用户原话”注明经 Dashboard「新建任务」与请求编号 `dashboard:<command_id>`，引用标记之后的原话；以这句话为依据的用户决定（`VerifiedSource`，例如答复、需求修改）记渠道 `main-session`、`via: "dashboard"`、`message_ref` 为 `dashboard:<command_id>`；有疑问时在主会话中问用户（用户在 workdeck 中打开主会话回答）；然后规划与派发。同一 `command_id` 再次到达（Dashboard 重启后的重试）不再受理：请求编号在任务目标中，接手的主会话也能查到。
3. 由 Dashboard 的消息开始的一轮不是用户亲手输入的：派发需要新会话时按上一张表，有待命会话用待命会话，否则认领备用会话（上文“派给任务”）；都没有时任务留在“待启动”，主会话在回复中说明。请求在用户亲手输入的一轮中途到达时，这一轮仍是用户的 turn（按开始这一轮的消息判断，DN018 §4 第 4 条）：照常新建会话，不用备用会话。

用户直接发消息（workdeck 门户或 app 侧栏）：未认领的备用会话的 UserPromptSubmit hook 遇到其他会话转来的消息之外的消息（不带 `<cross-session-message>` 包装，也不是建立时的 prompt）时，记录 `spare.claimed`（`as: chat`，`via: direct`，不记原文），之后这个会话就是用户的对话。

**进程停了、已归档或已删除（T380）**

用户 2026-11-30 重启 Claude app 后，10 个备用会话都被列为“不在运行”而退役，主会话又新建了 10 个。用户：“为什么？不能发一个消息什么的吗？为什么必须要创建新的？”，并要求“把「不在运行」拆成两种：会话还在但进程停了（比如 app 重启），保留，认领时消息会唤醒它；会话已被删除或归档，才退役”。

宿主中的会话分两层：会话本身（app 侧栏中的一项，有标题、目录与对话）和运行它的进程。app 重启后进程都停了，会话还在；给它发消息时 app 重新启动进程，会话照常开始新的一轮（同一次重启后，主会话给 T372、T368、T375 等 worker 会话发消息，它们都立即开始了新的一轮；T363 C1：空闲约 2.4 小时后发消息仍正常）。重新启动的进程加载当前的插件，所以“旧会话仍运行旧版本的 tsw MCP”只适用于一直在运行的会话。用户在侧栏归档或删除的会话则不能再用。

| 宿主中的情形 | 怎样判断 | `host` | 处理 |
| --- | --- | --- | --- |
| 进程在运行 | 会话登记中有它（CC038） | `running` | 可用，认领时优先 |
| 会话还在，进程停了（例如 app 重启） | 登记中没有它；`get_session` 返回它，`isArchived` 为 `false` | 核对前 `unverified`，核对后 `checked` | 保留，不退役；核对后可认领，认领消息会唤醒它 |
| 已归档 | 登记中没有它；`get_session` 返回 `isArchived: true` | — | 退役（`spare.closed`），不再调用 `archive_session` |
| 已删除 | 登记中没有它；`get_session` 报告找不到 | — | 退役（`spare.closed`） |

tsw 只读得到会话登记（进程），读不到会话是否已归档或删除：这只有宿主的会话工具知道，所以由主会话核对、tsw 记下结果。`get_session` 的 `isRunning` 不用来判断：它不表示进程是否在（T380 核对：进程在运行、登记中有它的空闲备用会话，`isRunning` 为 `false`）。

- 核对（`attention.spares.verify`）：可用的备用会话不在登记中、也还没有核对过时列在这里。它们仍算在池中（不列入退役，也不因此要补充）。主会话在任何一轮（不创建会话，不受 G-WINDOW 约束）逐个 `get_session`，再 `spare_check`：返回它且未归档为 `present`（记 `spare.checked`，`host` 变为 `checked`）；`isArchived: true` 为 `archived`、找不到为 `missing`（都记 `spare.closed`：`outcome: missing`、原因 `gone`、`host` 为核对结果，删除空目录；下一个用户的 turn 补充）。调用出错而不是报告找不到（例如宿主暂时不可用）时不记录，下一轮再核对。主会话的 Stop hook 在 `verify` 非空时提醒一次（任何一轮，与退役相同）。
- 一次核对管到它退役或被认领：没有认领的备用会话只在收到消息时运行，进程停了之后不会自己回到登记中，所以核对过的不再列出。核对之后用户才归档或删除它的，在认领时发现（上文“派给任务”第 3 步：`running` 为 `false` 时绑定前再 `get_session`），或到 `max_age_hours` 退役时 `archive_session` 报告不存在（`missing`）。它又出现在登记中时（例如用户直接给它发了消息）按 `running` 处理。
- 认领：在运行的优先，其次是核对过的；没有核对过、不在运行的不认领（`no_spare`，结果列出 `unverified`），所以 app 重启后第一次派给备用会话之前，主会话先处理 `verify`。

**过期、回收与归档**

- 退役（`attention.spares.retire`）：可用的备用会话建立已超过 `scheduling.spare.max_age_hours`（默认 24：长时间空闲后投递只验证到约 2.4 小时，T363 C1；一直在运行的会话在产品更新后仍运行旧版本的 tsw MCP），或超出目标大小、池已关闭。只是进程不在运行不退役（上文）。主会话在任何一轮归档它们（`archive_session` 不需要用户的 turn，DN037），记 `spare.closed`（附工具回执）；下一个用户的 turn 再补充。
- 宿主拒绝归档（例如会话正显示在屏幕上）时记 `spare.closed` 的失败回执（`outcome: failed`），不再提醒，之后不再认领它。
- 退役后它的空目录 `spares/S<n>` 由 `spare_close`（核对为已归档或已删除时由 `spare_check`）删除（目录不空时保留并在结果中说明）；派给任务的会话移走后，空目录同样删除。
- 未认领的备用会话被用户在侧栏归档或删除：它不在登记中，核对时 `get_session` 报告已归档或找不到，`spare_check` 记 `spare.closed`（`outcome: missing`，原因 `gone`）；到期退役时才发现的，归档时宿主报告不存在，同样记 `missing`。
- 派给任务的会话按 attempt 的规则改名与归档（DN037）；作为对话的会话由用户自己处置，tsw 不改名（会话自己按首条消息改）、不归档。

**显示**

- `attention.spares`：见上文；Stop hook 的提醒见上文“补充”（补充）、“进程停了、已归档或已删除”（核对）与“过期、回收与归档”（退役）。
- Dashboard：页头标题旁的「＋ 新建任务」按钮，小圆标为可用的备用会话数（为 0 时琥珀色，仍可点），点开是「新建任务」对话框，对话框列出池的状态（DN026）。静态 `views/STATUS.html` 没有这个按钮。
- workdeck 的会话标签（DN018 §2）：未认领的备用会话为 `spare S<n>`，作为对话的为 `chat S<n>`；派给任务的按 worker 标注。

**事件**（不属于任何任务，不改变任务状态，与例行会话的事件一样记在账本中）：`spare.start_requested`、`spare.created`、`spare.not_created`、`spare.claimed`（`as: task | chat`，任务与 attempt，或来源）、`spare.moved`（派给任务的会话已移到任务目录，或移动失败）、`spare.lost`、`spare.closed`。派给任务时任务一侧照常是 `attempt.start_requested`（带 `spare`）与 `attempt.bound`。

T363 第一版的 Dashboard「新建会话」（认领一个备用会话作为用户的普通对话，`spare.claimed` 的 `as: chat`、渠道 `status-app`）已由「新建任务」取代（用户 2026-11-29 确认不保留，M-T363-10）。为它加的 MCP 工具 `spare_claim` 与 `spare.claimed` 的 `page_command` 字段按只增不删保留，不再有调用方；已写入的这类事件照常归约。

**与 T362、F-T360-2 的关系**

- T362（workdeck 为 GitHub Copilot 新建会话）走 Copilot 的“经创建者会话”路线（T360 DN002 §3.1）：Copilot app 允许由消息开始的一轮建会话，不需要备用池，与本节互不影响。
- F-T360-2（workdeck 门户自己的“新建会话”，含 Claude Code）：同一台机器上 Claude Code 的备用池只有这一个，由 tsw 维护，只供主会话派发任务与用户直接发消息认领。要在手机上开始一个任务，用户在 workdeck 中打开 TaskSteward Dashboard 插件点页头的「＋ 新建」新建任务，或直接给主会话发消息；要一个普通对话，在会话列表中直接给标着 `spare` 的会话发消息。workdeck 以后为 Claude Code 实现 create 帧时不另建第二个池。

## 附录 A：备用会话目录的备选方案（T363，存档）

DN038 采用方案 A：备用会话在自己的空目录中等待，派给任务时自己建好任务目录再 `change_directory` 过去（用户 2026-11-26：“备用的时候在一个空的不用的folder下面，被assign taskid和repo以后再改”，T363 实测后采用）。

| 方案 | 内容 | 未采用的原因 |
| --- | --- | --- |
| A（采用） | 在自己的空目录中等待；认领时会话自己 `git worktree add` / `mkdir` 出任务目录，再 `change_directory` 过去 | — |
| B | 建在执行目录的根 `work/`，认领后 worker `cd` 到 worktree 工作，不移动（T363 设计初稿） | 会话目录不是 worktree：仓库的项目设置（hooks、权限规则）、`.mcp.json` 与项目插件不生效；方案 A 实测能移动后不再需要 |
| C | 按仓库预建：补充时为常用仓库各建一个 worktree 作为“槽”，会话建在槽中；认领时在槽中切到任务分支 | 要事先知道哪些仓库会用到、各备几个；执行目录不再是 `work/<任务>/<attempt>`，与接手原执行目录（DN002 §5.4）冲突；不是仓库任务与用户的对话还要另一种槽 |
| D | 移到 tsw 建好的目录，由用户在设置中给 `change_directory` 加允许规则 | 要改用户的权限设置（会话不能代改）；没有规则时被拒（T363 实测，T360 E-C3）。方案 A 不需要任何设置 |
| E | 不备会话，用计划任务启动器在需要时新建（T334） | 用户 2026-11-22 决定不采用（CC001 §2.1）：会话只能在建启动器时的目录中工作，不在普通会话列表中 |

Dashboard 的入口（T363 第一版）：页头「新建会话」按钮认领一个备用会话作为用户的普通对话，把首条消息写进它的 inbox。用户 2026-11-29 改为「新建任务」（M-T363-9：“我要的新建会话是可以新建一个task，正常走tsw的各种state machine和流程的”），入口移到状态卡片一行，不保留普通对话（M-T363-10）。

## 附录 B：区分“进程停了”与“已归档或删除”的备选方案（T380，存档）

DN038“进程停了、已归档或已删除”采用方案 A：主会话用宿主的 `get_session` 核对一次，tsw 记下结果。

| 方案 | 内容 | 未采用的原因 |
| --- | --- | --- |
| A（采用） | 不在登记中的列入 `verify`；主会话 `get_session` 后 `spare_check` 记下（`spare.checked` 或 `spare.closed`）；核对过的不再列出 | — |
| B | tsw 直接读 app 自己保存会话信息的文件（Claude 桌面 app 的数据目录下按会话 ID 存放的 JSON） | 不是公开的接口：位置随 app 的发行版本不同，格式随时可能改变；测试也不能依赖它。宿主的会话工具是公开接口 |
| C | 不核对：不在登记中的一律保留，只在认领失败或到期退役时发现已归档或删除 | 用户在侧栏归档的备用会话在池中占位最多 `max_age_hours`，这期间池不补充，认领时还会先选到它 |
| D | 每一轮都核对、不记录结果 | app 重启后每一轮都要对每个备用会话调用一次 `get_session`；Stop hook 也无从知道是否已核对，不能提醒 |
| E | 认领之前每次都 `get_session`，不另外核对 | 同 C：已归档的会话不退役、池不补充；认领时的再看一次只作为 A 的补充（核对之后才被归档的） |
