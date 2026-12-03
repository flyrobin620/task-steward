# CX013 Codex 会话适配器

## 1. worker 会话的两种适配器

### 1.1 `codex-app`（delegated，经桌面 app 的工具）

桌面 app 以内置插件 `codex-app-tools` 把 `codex_app` 工具交给 app 中的模型 [静态]：

| DN013 §2 动作 | 工具 | 说明 |
| --- | --- | --- |
| create | `create_thread`：`title`、`prompt`、`target`（`project` + `projectId` + `environment: local / worktree`，或 `projectless`）、`model`、`thinking` | **没有任意 `cwd`**：只能用 `list_projects` 中已登记的项目，或让 app 建 worktree；与 Copilot 的 B1（T277）同一问题。tsw 建的 worktree 需先 `create_project` 登记，或由 app 建 worktree、tsw 接管 |
| deliver_brief / send | `send_message_to_thread` | 工具说明要求“用户明确授权”；默认每次弹出批准 |
| observe | `read_thread`、`wait_threads` | `wait_threads` 也是唤醒主会话的手段 |
| find | `list_threads`（标题） | — |
| close | `set_thread_archived` | — |
| 改名 / 分组 | `set_thread_title`、`create_sidebar_section`、`move_thread_to_sidebar_section` | 用于 CX018 |

它与 `claude-app`、`copilot-app` 同构，但多了每次调用的批准与“用户明确要求”的模型约束，且项目登记要用户参与。保留为备选，未实测。

### 1.2 `codex-app-server`（direct，T369 原型）

tsw 自己经 `codex app-server` 建线程（`tsw/host/codex_threads.py`）：

1. `thread/start`：`cwd` 为 `attempt_start` 返回的目录（仓库任务为执行目录下的 worktree），`model`、`sandbox: workspace-write`、`approvalPolicy: never`，`config.sandbox_workspace_write.writable_roots` 加执行目录，`config.mcp_servers.tsw` 只为该线程注册本数据目录的 `tsw mcp`（环境 `TSW_HOST=codex`，工具放行：每次调用由 tsw 自己按角色检查）。同步返回线程 ID。
2. `thread/name/set` 为会话名 `txxx-aN-gK`。
3. 主会话以线程 ID 调用 `attempt_reconcile`（`outcome: created`）完成绑定，再 `turn/start` 投递 prompt。
4. `thread/list`（`searchTerm` = 会话名）在第一轮之后找回线程；结果未知时以此对账。
5. 结束：`thread/archive`。

原型的边界：线程在 tsw 启动的 app-server 进程中运行，进程结束会中断正在运行的一轮。正式实现需要一个常驻的承载进程：用 Codex 自己的共享守护进程（`codex app-server daemon`，`codex agents` / `codex queue` 使用的那一个），或由 tsw 的常驻服务（与 Dashboard 服务同类）持有 app-server。线程保存在用户的 Codex 目录中（与桌面 app 共用 `state_5.sqlite`），但**桌面 app 运行中不会发现其他进程新建的线程，重启 app 后才列出**（T369 POC，用户实测）。用户在桌面 app 中打开线程后，app 成为它唯一的写入者：其他进程 `thread/resume` 或 `codex exec resume` 被拒（“already has an active writer”，实测）；这时 `codex queue --thread <id>` 投递的消息由 app 作为下一轮运行（实测）。所以投递的规则是：先直接续用，遇到 active writer 改经 `codex queue`。按线程注册的 tsw MCP 在别的客户端续用时不带上（实测），线程要在桌面 app 中也有 tsw 工具，须在用户的 Codex 配置中注册 tsw（T369 POC：注册到 `~/.codex/config.toml` 并重启 app 后，用户在 app 中发的一轮与经 `codex exec resume` 的一轮都调用了 tsw 工具，实测）。用户级注册让用户的所有 Codex 线程都启动 tsw MCP；不被 tsw 认识的线程只开放 `whoami`。

能力声明（原型）：`execution=direct`、`user_direct_chat=true`（桌面 app 或 `codex resume`）、`wake=push`（`turn/completed`）、`dispatch_window=false`、`open_existing_dir=true`、`timer`：见 CX001 §4。`interactive` 与 `prestart` **只部分满足**：DN006 §4.1 要求创建结果未知时能凭代次找回会话，而线程第一轮之前按名称与目录都列不出（G5）。原型在 `thread/start` 返回后立即记下线程 ID，命名失败时把 ID 随错误交回（`thread_unnamed`）；但取得 ID 之后、登记之前进程退出时，线程只能留作孤儿。正式实现前须补上可验证的恢复：例如建线程后先跑一个不调用工具的空轮次再登记（之后即可按名称找回），或在建线程前把预分配的标识写进线程（Codex 目前没有这样的参数）。

## 2. worker 承载与派发（`codex-app-server`）

### 2.1 创建：`session_launch`

主会话（Codex 线程）没有建线程的宿主工具，tsw 直接建（DN006 §4 的 direct）。新增主会话工具 `session_launch(task_id, attempt, generation)`，用在 `attempt_start` 之后，代替 Claude 的 `start_session` + `attempt_reconcile`：

1. 校验：attempt 处于 `starting`、代次有效、worker 适配器为 direct 且 `interactive`。
2. 读恢复文件 `cache/codex-launch/<会话名>.json`（可重建的缓存）：已有线程 ID 时跳到第 5 步（重试幂等）。
3. 启动一个短命的 `codex app-server`（stdio，同 CX004 的评审器）：`thread/start`（`cwd` 为 `attempt_start` 准备的目录，`model`、`sandbox: danger-full-access`、`approvalPolicy: never`，不按线程注册 MCP：用插件的），`thread/name/set` 为 `attempt_start` 返回的标题，移入侧栏分组（§3）。
4. **先写恢复文件（线程 ID、会话名、代次），再做任何会让线程运行的事。**
5. 运行第一轮：prompt 为 `attempt_start` 返回的 `prompt`（派发为 worker 说明 + 任务指令，预启动为待命说明），经 §2.2 的承载方式启动。这一次投递有固定的投递 ID 与输出文件，先记进恢复文件再启动；承载脚本运行 Codex 之前以独占创建的方式认领这次投递（输出旁的 `.claim`），认领不到的承载脚本什么都不运行，所以同一次投递 Codex 至多运行一次。prompt 在启动任何承载脚本之前完整写入投递旁的 `.prompt`（先写临时文件再改名），承载脚本把这个文件作为 Codex 的输入，不经父进程的管道：父进程中途退出也不会让 Codex 收到截断的 prompt；重试沿用同一个文件。
6. 第一轮被 Codex 接受（§2.2 的判据）后，记账：派发为 `attempt.bound`（T08，`brief_delivered` 的回执为承载进程的启动记录），预启动为 `attempt.prestarted`。会话 ID 为线程 ID。
7. 返回线程 ID、标题，以及给用户的打开方式（Codex app 需要重启才看到，§3.3）。

结果未知时（工具超时、主会话中断）主会话重新调用同一 `session_launch`：第 2 步的恢复文件让它续上而不是再建线程；记下的投递还没有被认领时，重试为同一次投递再启动承载脚本（不新建投递），由认领到的那一个运行 Codex；等待之后仍没有证据时返回 `unknown`（保留恢复文件，不记 `not_created`）。恢复文件也丢失时按 §2.3 对账。

### 2.2 承载：每一轮一个 Codex 自己的进程（G3）

原型在 tsw 自己启动的 app-server 中跑一轮，进程结束就中断这一轮（CX001 §6 G3）。正式实现：

- **每一轮由 `codex exec resume <线程 ID> -` 运行**，prompt 从标准输入传入，`-c` 给出模型、推理强度、`sandbox_mode`、`approval_policy`。tsw 以分离方式启动它（Windows 上 `DETACHED_PROCESS`、新进程组，不继承 tsw 的控制台与管道），**它是 Codex 自己的进程，一直运行到这一轮结束**，与启动它的 tsw MCP 进程、主会话线程的生命周期无关。（**这一条后来被实测推翻**：从 MCP 工具中启动时，它脱离不了调用方 Codex 的 job，会被一起结束，见 CX006 §8.1。下一条的 M3 是从 Codex 之外启动的。）workdeck POC 用同一条路径给线程发消息并跑通 [实测 T369]。
- 线程被 Codex app 持有时（用户在 app 中打开了它），`exec resume` 被拒（“already has an active writer”）[实测 T369]：改用 `codex queue --thread <线程 ID> --message <文本>`，由 app 作为下一轮运行 [实测 T369]。规则与 workdeck 一致：先直接续用，遇 active writer 改经队列。
- 实测：分离启动的 `codex exec resume <ID> --json -c sandbox_mode="danger-full-access" -c approval_policy="never" -` 在启动它的进程退出后跑完整的一轮（shell 命令与 `apply_patch` 都成功），线程记录的 `sandbox_policy` 为 `disabled`、`approval_mode` 为 `never` [实测 M3]。
- “被接受”的判据：`--json` 输出在限时内出现 `turn.started`（在 `thread.started` 之后）[实测 M3]；或 `codex queue` 成功返回。进程的输出写到 `cache/codex-turns/<线程>/<时间>.jsonl` 供排查（缓存，可删），退出码与结束时间写到同目录的 `.done`。
- 不用 Codex 的共享守护进程 `codex app-server daemon`：桌面 app 运行时它的控制 socket 不存在（`daemon version` 连接失败），app 不经它运行 [实测 M4]，所以它既不能让 app 看到新线程（G6），也只是多一个要管理的常驻进程。
- 不用 tsw 的常驻服务（Dashboard 服务）持有 app-server：它重启或更新时会中断所有 worker 的一轮，且把 worker 的生命周期绑在一个与 Codex 无关的进程上。

### 2.3 找回与第一轮之前的线程（G5）

- 线程在第一轮之前 `thread/list` 列不出来，但已经在线程库 `state_5.sqlite` 的 `threads` 中（带名称，`first_user_message` 与 `preview` 为空）[实测 M3]。它**什么都做不了**：没有任何一轮就没有工具调用与写入。workdeck 不列出 `first_user_message` 为空的线程（DN016）；桌面 app 是否在重启后列出它未实测 [推断：app 也用 `thread/list`，不列出]。
- §2.1 的顺序保证：凡是运行过的线程，其 ID 都先写进了恢复文件。所以结果未知时：
  1. 恢复文件在：按其中的线程 ID 续上；
  2. 恢复文件不在：`thread/list`（`cwd` = attempt 目录）找本目录的线程，第一条用户消息带本代次的关联标记（prompt 首行 `tsw-session: <会话名>`）的就是它，补记绑定；
  3. 都找不到：线程没有运行过（或不存在），以 `not_created` 收口（DN002 T09，代次作废，下一次用新代次）。可能留下的未运行线程不可见、不运行，无需清理。
- 第一轮在限时内没有开始时：没有承载脚本认领这次投递的，tsw 把认领标为作废（`void`），之后到达的承载脚本不运行 Codex，以 `not_created` 收口；已被认领（Codex 已在运行）的，结果为 `unknown`，不收口、不再投递。重试时启动替代的承载脚本失败（找不到 `codex`、启动出错）同样先尝试作废认领：只有 tsw 自己作废成功才以 `not_created` 收口，已被认领时为 `unknown`。
- 能力声明因此满足 DN006 §4.1 的关联标记条件（`correlation_tag`）：`codex-app-server` 的 `interactive` 改为 `true`，DN006 §4.1 与 §9 B7 相应更新。

### 2.4 消息：`session_send`

Codex 线程之间没有跨会话消息。新增工具 `session_send(to, message)`，tsw 经 §2.2 的方式（续用或队列）给另一个 tsw 会话投递一轮：

| 调用者 | 允许的收件人 | 用途 |
| --- | --- | --- |
| worker | `whoami.orchestrator_session`（当前持租主会话） | 唤醒（`wake`） |
| 主会话 | 本数据目录登记的 worker 与备用会话 | 派发待命会话、任务书更新、转达答复 |

- 工具结果的 `wake` 在 Codex 宿主上指向 `session_send`（Claude 仍为 `send_message`）。
- **投递的消息不是用户的话**：tsw 在消息首行加 `<tsw-session-message id="…" from="…">`，并在 `cache/session-messages/<id>` 记下正文摘要。UserPromptSubmit hook 看到首行标记且摘要相符时，按“其他会话的消息”处理（不登记为用户消息，DN018 §4）；没有记录或不符时仍当作用户的话（用户自己输入同样文字不会被误当作系统消息而丢失）。
- 不做自动重发：投递结果未知时返回 `unknown`，由调用者对账（同 workdeck 的规则）。

### 2.5 停止、标题与归档

- tsw 能直接改 Codex 线程的标题与归档（`thread/name/set`、`thread/archive`）。DN037 的标题与归档仍由账本驱动：`attention.sessions` 中 `codex-app-server` 会话的条目，主会话调用新工具 `session_apply(task_id, attempt, action)`，由 tsw 执行并记 `session_record`（Claude 会话仍由主会话用宿主工具执行、再 `session_record`）。
- “只改 tsw 给的标题”（DN037）不变：先 `thread/read` 读当前标题，与 tsw 记下的不同时视为用户改过，不动。
- 停止运行中的一轮：`turn/interrupt` 需要持有线程的进程；tsw 只在自己启动的承载进程上做（结束该进程），app 持有时不能停，结果写明。

## 3. 侧栏分组与标题

### 3.1 分组

- 每个数据目录一个线程分组“TaskSteward · <数据目录名>”：第一次 `session_launch` 时 `threadSection/create`，分组 ID 记在 `cache/codex-section.json`，之后先按 ID 核对（分组被用户删掉时重建）。
- worker 线程建好后 `thread/section/move` 移入。主会话线程不移动、不置顶：它是用户自己建的线程，协议也没有置顶的方法（线程库有 `is_pinned` 列与名为 “Pinned” 的分组，但没有对应的请求 [实测 M4]）。

### 3.2 标题

沿用 DN037：`[待命] <基准>`、`<基准>`、`[已验收] <基准>`、`[已取消] <基准>`，基准含任务 ID。Codex 线程标题就是线程名，找回不依赖标题（§2.3 用恢复文件与关联标记），所以标题不必带会话名。

### 3.3 桌面 app 运行中看不到新线程（G6）

T369 用户实测：Codex app 运行中看不到其他进程新建的线程，重启 app 后才出现。本设计不能消除它（除非 M4 证明守护进程路线可见），处理为：

- `session_launch` 的结果与主会话的派发汇报写明“Codex app 需要重启才看到新 worker”；workdeck 读 Codex 的线程库，立即可见（DN016）；
- 用户在 app 中打开 worker 之后，tsw 与 workdeck 的投递自动改经队列（§2.2）；
- 标题、分组的改动在运行中的 app 中是否可见，留到 S3 的用户验收时看（需要用户在 app 中确认），结果写回本节。
