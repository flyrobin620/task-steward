# DN037 worker 会话的标题与归档

用户 2026-11-11 要求（T272）：任务验收后，对应 worker 会话的标题加上“[已验收]”前缀，验收来自主会话、终端命令（`user-cli`）还是 STATUS 应用（`status-app`）都要处理；用户手动改过标题的会话不自动改名（“我手工改名的你就不能自动改了”）。2026-11-12 用户决定：由主会话执行；同一机制顺带做取消的任务加“[已取消]”前缀、派发给待命会话时去掉待命标记，以及 `sessions.archive_on_accept` 的验收后归档。

用户 2026-11-18 要求（T302）：“（待命）等状态也放前面。。另外archived task也自动archive session”。待命标记与“[已验收]”一样作为前缀（“[待命] <基准>”），便于在侧栏按前缀辨认；任务归档（含 T24 自动归档）后，按 `sessions.archive_on_archive` 归档它保留的 worker 会话。

会话标题只能由宿主中的会话调用会话工具修改（Claude Code 见 [CC037](claude-code/CC037-worker-session-titles.md)），终端命令与 STATUS 应用不在会话中，所以由 tsw 从账本算出“哪些会话的标题或归档还没跟上任务状态”，由主会话执行并记录回执。标题与归档不是任务状态：不改变任务状态与 revision，不进入状态图，也不算业务变化（不推迟自动归档，T24）。

**基准标题与 tsw 记下的标题**

- `attempt_start` 接受主会话给的简短标题 `session_title`（不给时为“<任务> <任务标题>”，截到 50 个字符），作为这个 attempt 的**基准标题**，并返回创建会话时要用的标题：预启动为“`sessions.title_on_standby` <基准>”（默认“[待命] <基准>”），派发为“<基准>”。二者记在 `attempt.start_requested` 上。主会话创建会话时原样使用；实际用了别的标题时，`attempt_reconcile` 带回实际的标题。
- **tsw 记下的标题**是 tsw 最近一次让会话使用的标题：创建时的标题，之后每次改名成功（或核实已是应有标题）后更新。
- 本版本之前创建的 attempt 没有基准标题：不自动改名，也不列入待处置；是否一次性补加由用户决定（T272 报告）。

**应有的标题**（由任务状态与 attempt 阶段算出）

| 情形 | 应有的标题 |
| --- | --- |
| attempt 处于 `standby` | “`sessions.title_on_standby` <基准>”（默认“[待命] <基准>”） |
| 任务为 `accepted` | “`sessions.title_on_accept` <基准>”（默认“[已验收] <基准>”） |
| 任务为 `cancelled` | “`sessions.title_on_cancel` <基准>”（默认“[已取消] <基准>”） |
| 其他 | “<基准>”（因此投递给待命会话后要去掉“[待命]”前缀） |

三种状态标记都是前缀，与基准标题之间隔一个空格；前缀配置为空字符串时，对应情形的应有标题就是“<基准>”。只处理会话可能还在的 attempt：阶段为 `standby`、`live` 或 `stopped`，有会话引用；任务已验收或已取消时也包括 `closed` 的 attempt（例如 `sessions.archive_on_archive` 为 `false` 时，取消前关闭的待命会话留在宿主中，同样加“[已取消]”前缀；会话已归档时读取结果会说明，记为 `missing`）。`replaced` 的会话不再处理。任务已归档（`archived`）时不再改标题，只按下文“任务归档后归档”处理。

**改名是尽力而为（T423）**：用户 2026-12-07 决定（M-T423-2）：“F4不需要这么复杂，包括CC可以统一为best effort：能改就改。当然需要一个rename_peer的声明，这样ghcp由自己改，CC由主会话改这个不变”。T272 起 tsw 先读当前标题、与 tsw 记下的标题比较，不同就认定用户改过、以后不再改名；这在 Copilot app 上会误判（App 截短并改写名称的大小写，会话名停在创建时的 `t001-a1-g1`，T406 与 T423 实测）。现在对所有宿主统一为：执行前仍读取会话（用来发现会话已不存在或已归档，以及已是应有标题时省去改名），其余一律改名，不再判断标题是谁设的：

| 当前标题 | 处理 | 结果（`outcome`） |
| --- | --- | --- |
| 等于应有的标题 | 不改名，tsw 记下的标题更新为它 | `already` |
| 其他（包括用户改过的标题） | 改名为应有的标题。宿主要求用户确认时（Claude app 改用户设定的标题时弹出确认，T272 实测）由用户决定，用户拒绝就记失败 | 先记 `asked`；改名成功为 `renamed`，工具报错或用户拒绝为 `failed` |
| 会话不存在或已归档 | 不改名；这个 attempt 之后不再处理标题与归档（还应归档的，同时记 `attempt.closed`，附原因） | `missing` |

每个应有的标题只改一次：改名的回执记下后（`renamed`），tsw 记下的标题就是它，清单不再列出，宿主之后显示的样子（Copilot 截短、改写大小写）不再比较；同一应有标题记过 `failed` 的不再提醒。T423 之前记为 `user_title` 的 attempt 照旧不再改名（不改写历史）。

**谁改名**：会话适配器声明 `rename_peer`（主会话能改其他会话的标题，DN049 §8）。Claude app 能，由主会话改；Copilot app 的会话只能给自己改名，`session_check` 的 `rename` 带 `by: "session"`，主会话发消息请该会话自己改名（CP013），回执照样由主会话 `session_record`。读取会话时，返回没有 `title` 而有 `name` 的（Copilot 的 `get_session`）以 `name` 作为标题、`id` 作为会话 ID。

**会话的归档**：tsw 在三个时机归档 worker 会话，都由主会话调用宿主工具执行：

| 时机 | 配置（默认） | 哪些会话 |
| --- | --- | --- |
| 任务验收后（`accepted`） | `sessions.archive_on_accept`（`false`） | 阶段为 `standby` / `live` / `stopped` 的 attempt 的会话，标题处理完（任何结果）之后 |
| 任务取消时（T25） | `sessions.archive_on_archive`（`true`） | 可控的待命会话，在取消前处置（DN035）；执行中的会话按 T25 先停止，取消后加“[已取消]”前缀并保留 |
| 任务归档后（T24 自动归档、T26） | `sessions.archive_on_archive`（`true`） | 归档时仍保留的会话：阶段为 `standby` / `live` / `stopped` 的 attempt 的会话（验收后保留以便回看的、取消时停止后保留的）；不再改标题 |

成功记 `attempt.closed`（工具回执，附 `disposition: archived` 与所依据的配置 `via`），失败（例如宿主拒绝归档正在工作或显示在屏幕上的会话）记 `attempt.session_updated`（`action: archive`，`outcome: failed`），会话不存在或已归档时同样记 `attempt.closed`（附原因）。验收后归档失败过的会话，任务归档后仍标为 `failed`（不改变投影的归约规则，旧投影不需要重建），主会话可以再执行一次。用户改过标题不影响归档：归档是用户自己打开（或保持默认）的配置。`sessions.archive_on_accept` 为 `false` 时，验收后的会话留在侧栏供用户回看，直到任务归档（`policies.auto_archive_days`，默认 7 天无业务变化）才归档。

**已归档任务的会话回执**：已归档的任务不可变（DN002 §8 第 5 条），指的是任务状态、revision、目标、产出与决定。会话处置的回执（`attempt.session_updated`、`attempt.closed`）不属于这些：它们只记录宿主中会话的去向，不改变任务状态与 revision，也不算业务变化，所以任务归档之后仍可记录。T24 由 tsw 在会话之外执行，会话只能在归档之后由主会话处置；先处置会话、再归档任务的做法见附录 A。

**事件**：`attempt.session_updated`（主会话，经工具记录），`action` 为 `title` 或 `archive`，`outcome` 如上（另有 `asked`：检查返回改名时记下要改成的标题，当时读到的标题既已认定是 tsw 的，也成为 tsw 记下的标题），附应有的标题、当时读到的标题、原因（`standby`、`dispatch`、`accepted`、`cancelled`；归档另有 `archived`）与工具结果原文。它不改变任务状态与 attempt 阶段；`title` 的 `renamed` / `already` 更新 tsw 记下的标题，`missing`（以及 T423 之前记下的 `user_title`）让这个 attempt 不再处理。

**待处置清单与幂等**：`attention` 的 `sessions` 列出应有的标题与 tsw 记下的标题不同（且没有 `missing` 或 T423 之前记下的 `user_title`，同一应有标题没有记过 `failed`），或应当归档还没有回执（同样没有记过 `failed`）的 attempt：任务、attempt、会话、动作、应有的标题与原因（归档项另有所依据的配置 `via`）；记过 `failed` 的单独标明，不再提醒，主会话可以再执行一次。清单从账本算出，所以验收来自哪个渠道都一样。重复执行是安全的：每次先读当前标题，已是应有标题的只记 `already`。改名成功之后、记录回执之前任务状态变了（例如用户这时在终端验收），回执照样记下刚改成的标题（须是记为 `asked` 的那个；原因记为 `superseded`），清单随后列出新的应有标题。

**谁执行、何时执行**：主会话（持有调度租约时）按 `attention` 的 `sessions` 逐项执行，改名与归档都不需要用户 turn（不创建会话）：

- 在主会话中验收（`user_accept`）、取消（`task_cancel`）、归档（`task_archive`）或投递任务书（`attempt_deliver`）后，同一轮执行；
- 终端命令与 STATUS 应用的验收与取消、tsw 的自动归档（T24）：例行表的默认例行项 `session-scan` 发现新的待处置项后转给主会话（DN019 §5），主会话被唤醒后执行；
- 兜底：清单中有待处置项时，主会话的 Stop hook 在任何一轮结束前提醒一次（Claude Code 见 CC008 的 CC-S4），例行会话不在时也能在主会话的下一轮处理。

所以终端命令与 STATUS 应用的验收、自动归档在一个例行间隔内、或主会话的下一轮被处理。

**已有会话（T302 之前创建）**：规则对已记下标题的会话同样适用，不另做迁移步骤：

- 待命会话：tsw 记下的标题是旧格式“<基准>（待命）”，应有的标题变为“[待命] <基准>”，按上文的规则改名；派发时直接从旧格式改为“<基准>”。
- 已归档任务的会话：更新后 `attention` 的 `sessions` 列出已归档任务仍保留的会话（`sessions.archive_on_archive` 为 `true` 时），主会话逐个归档；可能一次出现较多项，按清单逐个处理即可，宿主拒绝的记 `failed`。
- tsw 没记下标题的会话（T272 之前创建）仍不处理。

## 宿主归档会话时删除 worktree（DN049 §3.2 第 7 条）

会话适配器声明 `close_deletes_dir`（归档会话时宿主删除它为会话新建的 worktree）时，`session_check` 在要归档的会话的登记 worktree 有未提交的改动、或当前提交不在任何远程分支中（既没有合并也没有推送）时返回 `action: hold` 与原因，不给出归档；这些问题解决后，下一次 `session_check` 照常给出归档。tsw 自己从不删除或移动登记的 worktree。Claude 的会话适配器不声明这项能力，行为不变。

## 附录 A：任务归档后归档会话的备选方案（T302，存档）

DN037 采用方案 A：任务先归档，会话随后由主会话归档，回执记在已归档的任务上。

| 方案 | 内容 | 未采用的原因 |
| --- | --- | --- |
| A（采用） | 任务按 T24 / T26 照常归档；`attention` 的 `sessions` 随后列出它保留的会话，主会话归档并记回执；DN002 §8 第 5 条写明会话回执不属于“不可变”的内容 | — |
| B | 任务到达自动归档期限时先列出待归档的会话，会话归档（或确认不存在）之后才记 T24 | 自动归档依赖主会话与宿主：主会话不在、或宿主拒绝归档显示在屏幕上的会话时，任务一直停在 `accepted`；T26 也要同样处理，规则更多 |
