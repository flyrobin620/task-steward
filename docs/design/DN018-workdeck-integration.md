# DN018 workdeck 集成

## 1. 会话链接

会话链接（与嵌入方的约定，T266）：看板卡片（当前 attempt）与详细页（每个 attempt）对有会话（`session_ref`）的 attempt 渲染会话链接；静态 `views/STATUS.html` 的卡片同样有：

```html
<a class="session" href="<会话地址>" data-tsw-session="<session_ref>" data-tsw-task="<任务 ID>"
   data-tsw-attempt="<attempt>" data-tsw-adapter="<会话适配器>"
   data-workdeck-session="<session_ref>">会话名</a>
```

- `href` 是会话适配器给出的会话地址：`claude-app` 的格式见 [CC013](claude-code/CC013-session-adapter.md)。没有记录适配器的 attempt（导入或较早的记录）按 `claude-app` 处理。其他适配器没有会话地址时渲染为 `<span class="session">`，属性相同，没有 `href`。
- 四个 `data-tsw-*` 属性是对嵌入方的契约，只增不删。嵌入方（例如把本应用挂在自己路径前缀下的门户）按 `data-tsw-session` 识别会话，可以改写链接或接管点击，例如改为打开自己的会话页。嵌入方不应依赖 class 与链接文字。
- `data-workdeck-session`（T309）是 workdeck 插件协议的标准属性（workdeck DN005 §11.3）：值与 `data-tsw-session` 相同，所有适配器的会话链接都带。workdeck 门户凭它接管点击、在门户中打开会话，插件 manifest 不必声明 `sessionLinks`（见下方“workdeck 插件 manifest”）。它与四个 `data-tsw-*` 属性一样只增不删；`data-tsw-*` 照旧提供给其他嵌入方。
- 详细页的 `<main>` 带 `data-tsw-task="<任务 ID>"`，嵌入方据此识别当前显示的是哪个任务；详细页地址 `tasks/<任务 ID>` 也是契约的一部分，嵌入方可以从会话跳到对应任务的详细页。
- 看板头部的「调度租约」在有人持有时也把持有者 ID 显示为会话链接（含静态页）。它用主会话适配器生成宿主地址，带 `data-tsw-session`、`data-tsw-adapter` 和 `data-workdeck-session`，不虚构任务与 attempt；没有地址时同样用 `span`。门户地址由嵌入方生成，本地直接打开仍使用宿主地址。无人持有时只显示文字。

## 2. 会话标签端点

会话标签端点（与嵌入方的约定，用户 2026-11-18 要求，T297）：嵌入方的门户列出 agent 会话时，由本应用告诉它哪些会话属于 TaskSteward、是哪个任务的哪个 attempt、什么角色。契约由嵌入方 workdeck 定义（workdeck DN005 §10、决定 0023：插件给会话加标签，workdeck 不认识任务工具），取代 workdeck 中直接读本数据目录 `cache/state.sqlite` 的 tsw annotator；端点上线后 workdeck 删除 annotator。
1. 路径：`POST /workdeck/labels`（应用根下）。嵌入方在插件配置中声明 `"labels": {"path": "/workdeck/labels", "refreshSeconds": 10}`，经同一个插件代理（同一上游、同样的改写、插件自己的登录）请求；`tsw status serve` 与常驻服务（`tsw dashboard service`）都提供。
2. 准入：与页面相同的令牌 cookie 与 `Host` 核对（嵌入方的代理用 `query-token` 换得的 cookie，workdeck DN005 §7），`Origin` 缺省或为本应用，`Content-Type` 为 JSON，请求体至多 1 MiB。不要求 `X-TSW-Token`：代理不添加它（workdeck DN005 §7），而端点只读、不写账本，返回的是看板上已经显示的信息（会话 ID、任务、attempt、阶段、角色）。其他网页不能利用它：跨站请求不带 `SameSite=Strict` 的 cookie，JSON 请求要先经 CORS 预检而应用不回答预检，响应也不带 CORS 头；DNS 重绑定由 `Host` 核对挡住。
3. 请求：`{"sessions": [{"id": "<会话 ID>"}, ...]}`。会话 ID 优先按原值匹配宿主的会话 ID；未命中时，去掉一层门户提供器前缀（`copilot:` 或 `codex:`）再匹配。回答仍以请求原值为键，worker 的 `parent` 仍是主会话的宿主 ID，交接后跟随新持有者。按契约忽略不认识的字段；`id` 不是 1–512 个字符的字符串（或含不成对代理字符，不能以 UTF-8 写回）的条目跳过；请求体不是带 `sessions` 数组的 JSON 对象时返回 400（嵌入方保留上次的标签）。
4. 数据来源：每次请求从账本投影读取三类记录（与页面同一读取：投影先追上账本末尾；不写账本）：

   | 会话 | 来源 | `text` | `title` | `link` | `short` |
   | --- | --- | --- | --- | --- | --- |
   | worker | `attempts.session_ref`（每个 attempt 一个，按记录顺序） | `<任务> · <attempt> · worker` | `task: <任务>`、`attempt: <attempt>`、`phase: <阶段>`、`role: worker` 四行 | `/tasks/<任务>`（单任务视图，任务 ID 按 URL 路径段编码） | `w` |
   | 主会话 | `leases.holder_session`（持有租约的会话） | `orchestrator` | `role: orchestrator`、`lease: <租约名>` 两行 | `/`（看板） | `o` |
   | 例行会话 | `routine_sessions.session_ref` | `routine g<代>` | `role: routine`、`generation: <代>`、`phase: <状态>` 三行 | 无：例行会话不处理某个任务 | `r` |
   | 备用会话（T363，DN038） | `spares.session_ref`（未认领与作为对话的；派给任务的按 worker 标注） | `spare S<n>`（未认领）或 `chat S<n>`（作为对话） | `role: spare`（作为对话时为 `chat`）、`spare: S<n>`、`state: <状态>` 三行 | 无 | `s`（未认领）或 `c`（作为对话） |

   与 workdeck annotator（`src/annotators/tsw.ts` 的 `readAnnotations`）读同样的三张表、给出同样的文字与链接目标；`title` 就是门户为 annotator 标签显示的提示（它的 `detail` 逐行写成 `键: 值`）。一个会话可以有多个标签（例如主会话同时是某个 attempt 的会话），顺序为 worker、主会话、例行会话。annotator 的链接文字（「任务 T…」「任务看板」）不在契约中，门户按自己的方式显示链接。
5. 回答：`{"labels": {"<会话 ID>": [{"text": "…", "title": "…", "link": "/…", "short": "w"}]}}`，请求中的每个会话都有一项，没有标签的为空数组。`text`、`title` 是纯文本，各至多 256 个字符（超出截断），每个会话至多 64 个标签；`link` 是本应用 URL 空间中以 `/` 开头的路径，嵌入方加上挂载前缀（`/plugins/<id>`），没有链接时不带这个字段。worker 标签另有 `parent`（宿主没有父子会话时门户把它挂在哪个会话下，T369）。投影无法读取时返回 503（JSON，带原因），嵌入方保留上次的标签。
   - `short`（T415，配合 workdeck T413，workdeck DN005 §10 与 DN010 第 22 节）：标签的简写，门户在会话树中把有 `short` 的标签显示为一个圆圈，有链接时点圆圈打开链接（取代原来的「文字 + ↗」），完整标签在悬停与长按时显示。契约要求一到两个字符、不含空白与控制字符，否则门户丢弃它、照旧显示文字。本应用每种会话都给一个小写字母：worker `w`、主会话 `o`、例行会话 `r`、未认领的备用会话 `s`、作为对话的备用会话 `c`。没有链接的三种也给：会话树中 tsw 的会话统一成圆圈、行更短，这些会话本来就只有标记作用（门户中点击没有链接的圆圈等于点这一行），代数与备用编号在悬停时仍能看到。字母只按角色区分，不含任务或编号：同一会话的多个标签（例如主会话同时是某个 attempt 的会话）各自一个圆圈。
   - 只增字段：旧版门户按契约忽略不认识的 `short`，照旧显示 `text` 与 ↗；本应用不依赖门户版本。
6. 刷新与开销：嵌入方每个刷新间隔（默认 10 秒）对全部列出的会话查询一次，超时 2 秒。每次请求读三张小表并按 ID 过滤，不读账本全文，不渲染页面。
7. 契约：按 workdeck DN009 的规则只增不删，双方忽略不认识的字段，新字段可选；本应用的单任务视图地址 `tasks/<任务 ID>` 本来就是契约（见上方“会话链接”）。

## 2a. 使用统计页面

使用统计页面（与嵌入方的约定，用户 2026-12-08 要求，T427）：workdeck 的 daemon 每分钟采集一次使用计数、经 gateway 写入 Azure Monitor 托管的 Prometheus，管理员在门户的统计页查看（workdeck DN018、决定 0051）。插件以 Prometheus 文本格式提供自己的计数，manifest 的 `metrics.families` 列出取哪些 family 与 label 取值，其他一概不取（workdeck DN018 §3）。本应用是第一个提供计数的插件。
1. 路径：`GET /workdeck/metrics`（应用根下），经同一个插件代理请求；`tsw status serve` 与常驻服务都提供。准入与会话标签端点相同：令牌 cookie 与 `Host`，不要求 `X-TSW-Token`；只读、不写账本。
2. 回答：Prometheus 文本格式（`text/plain; version=0.0.4`），每个 family 带 `# TYPE`（gauge，或下表注明的 counter），来自页面同一份投影。计数器是账本中不会减少的事实的个数（Dashboard 重启不是归零）；可以撤销的事实（重新打开的任务失去 `done_at`、发现的处置会变）用 gauge。年龄按读取时刻计算，单位秒：

   | family | label | 计数 |
   | --- | --- | --- |
   | `tsw_tasks` | `status`（全部任务状态）、`kind`（`research`、`design`、`code`） | 各状态、各 kind 的任务数；全部组合都写，含 0，图表上看得出某状态归零 |
   | `tsw_questions_open` | 无 | 等用户回答的问题（`input_requests` 中 `pending` 的） |
   | `tsw_follow_ups_open` | 无 | `open` 的 follow-up |
   | `tsw_workers` | `phase`（`standby`、`starting`、`live`） | 未结束任务（不是 `done`、`accepted`、`cancelled`、`archived`）的当前 attempt 的 worker 会话：已绑定的（`standby`、`live`）与正在创建、尚无会话引用的（`starting`）；已结束任务的 attempt 在会话归档前仍为 `live`，不计入 |
   | `tsw_repos_active` | 无 | 有任务在 `dispatching`、`in_progress`、`waiting_user` 或 `verifying` 的仓库个数 |
   | `tsw_tasks_oldest_age_seconds` | `status`（`accepted`、`cancelled`、`archived` 以外的状态） | 各状态中最早的上次变化（`last_record`，否则 `last_activity`）距今的秒数；`done` 即等待验收的时间（T427 revision 5，S1） |
   | `tsw_tasks_completed_total`（counter） | `kind`、`outcome`（`accepted`、`cancelled`） | 曾经验收（`accepted_at` 非空）或取消（`cancelled`，或由 `cancelled` 归档）的任务（S2） |
   | `tsw_questions_answered_total`（counter） | `kind`（`in_session`、`escalation`）、`within`（`5m`、`30m`、`2h`、`12h`、`longer`、`unknown`） | 已解决（`resolved`）的问题，每个只计一次，分段在解决时确定：在会话内答复的会话内问题按 `asked_at` 到用户在会话中第一次回复（`responded_at`）的用时；在别处解决的（转交后由主会话代答等）与上报主会话的问题（没有时间）记为 `unknown`。迟到的回复不会让问题在分段之间移动（S3） |
   | `tsw_questions_open_age_seconds` | 无 | 最早的未回答的会话内问题已等的秒数（S3） |
   | `tsw_follow_ups` | `status`（`open`、`converted`、`dismissed`）、`kind`（`remaining`、`out_of_scope`、`idea`）、`age`（`lt7d`、`lt30d`、`older`，按 `recorded_at`） | 按状态、种类与年龄的 follow-up（S4） |
   | `tsw_review_rounds_total`（counter） | `verdict`（`pass`、`changes_requested`、`blocked`）、`reviewer`（`codex-app-server`、`claude-headless`、`copilot-cli`、`codex-exec`、`other`） | 有结论的评审轮次，按评审器（`reviewer` 的 `session`，只取适配器 ID，不取模型名）（S5、S11） |
   | `tsw_review_findings` | `severity`（`critical`、`high`、`medium`、`low`、`info`）、`disposition`（`fix`、`reject`、`defer`、`overruled`、`deferred_approved`、`untriaged`） | 评审发现与它们的处置（S5） |
   | `tsw_review_budget_exhausted_total`（counter） | 无 | 评审预算用尽（`judgments` 中 trigger 为 `review.budget_exhausted` 的条目）（S6） |
   | `tsw_spares` | `status`（`starting`、`available`、`not_created`、`claimed`、`lost`、`closed`、`retire_failed`） | 备用会话池（S7） |
   | `tsw_spares_idle_oldest_seconds` | 无 | 可用的备用会话自创建起等得最久的秒数（S7） |
   | `tsw_attempts` | `purpose`（`dispatch`、`prestart`、`unknown`）、`phase`（`planned`、`starting`、`standby`、`live`、`stopped`、`replaced`、`closed`） | attempt 按用途与阶段（S8） |
   | `tsw_scheduler_lease` | `state`（`held`、`expired`、`none`） | 调度租约：当前状态为 1，其余为 0（S9） |
   | `tsw_input_handoffs_total`（counter） | 无 | 被转出会话的会话内问题（`handed_off_at` 非空）（S10） |
   | `tsw_session_messages_total`（counter） | 无 | 记录到的会话消息（S12） |
   | `tsw_session_messages_via_total`（counter） | `via`（`workdeck`、`dashboard`） | 其中补记了来路的消息，按来路。来路在消息之后才补记，所以用两个只增不减的 counter，不用一个带 `other` 的 label（否则补记会让 `other` 下降，被 Prometheus 当作重置）（S12） |

3. 只有数字与声明过的取值：不写任务标题、问题、follow-up 标题、仓库名或其他文字。仓库名由用户取、可能透露工作内容、没有固定列表能限定，所以只报有进行中任务的仓库个数。代码不认识的状态（较新账本中的状态）不写：门户也会按声明丢弃它。
4. 投影无法读取时返回 503（JSON，带原因，不含本机路径），门户把这一分钟记为失败。
5. 契约：family、label 与取值只增不删（workdeck DN009）；新增状态在 tsw 更新后随 manifest 声明。

## 3. workdeck 插件 manifest

workdeck 插件 manifest（与嵌入方的约定，用户 2026-11-20 要求，T309）：workdeck 用一个 manifest 描述插件，`workdeck plugin add` 读取它把插件挂进门户（workdeck DN005 §11、决定 0030：插件协议，workdeck 不认识具体插件）。本应用按当前安装生成自己的 manifest，用户不再手写。
1. 内容（workdeck 插件协议第 1 版）：

   | 字段 | 值 | 理由 |
   | --- | --- | --- |
   | `workdeckPlugin` | `1` | 协议版本 |
   | `id`、`name`、`description` | `tsw`、`TaskSteward Dashboard`、一句说明 | `id` 是门户中的挂载名 `/plugins/tsw/` |
   | `spawn` | 运行时的 Python 解释器（有控制台输出的那个），参数 `-X utf8 -m tsw status serve --no-open --home <数据目录>`，工作目录为产品检出，不加环境变量 | workdeck 启动并停止它，读它输出中的第一个回环地址（带一次性令牌）；输出经管道，`-X utf8` 让它按 UTF-8 写，中文提示不出错（与垫片相同） |
   | `auth` | `{"type": "query-token"}` | workdeck 的代理用启动地址中的令牌换 cookie（workdeck DN005 §7），页面照常可用、按钮照常带页面里的令牌 |
   | `labels` | `{"path": "/workdeck/labels", "refreshSeconds": 10}` | 会话标签端点（见上方） |
   | `sessionLinks` | 不写 | 会话链接带标准属性 `data-workdeck-session`（见上方“会话链接”） |
   | `files` | `[{"root": "<数据目录>\\work", "path": "/work/"}, {"root": "<数据目录>\\runs", "path": "/runs/"}, {"root": "<数据目录>\\legacy", "path": "/legacy/"}]`（数据目录的绝对路径，按本机写法） | 本应用只读提供这三个目录中的文件（`work/` 只提供已登记的产出与 attempt 执行目录顶层的页面，见 DN029）。workdeck 门户据此把会话消息中指向这些目录的本机路径链接改写到本应用的挂载下（workdeck DN005 §11.5，T368；见下方“执行目录中的产出”第 8 条） |
   | `metrics` | `{"path": "/workdeck/metrics", "families": {…}}`：上方“使用统计页面”表格中的全部 family 及其 label 取值（如 `tsw_tasks` 的 `status` 与 `kind`、`tsw_workers` 的 `phase`） | 使用统计页面（见上方“使用统计页面”）；取值列表取自状态、kind 与 phase 常量，tsw 更新后新状态随 manifest 一起声明（T427） |
   | `senders` | `[{"from": "tsw-dashboard", "color": "#3b5bdb"}]` | `from` 是本应用把用户的话作为消息投递到会话时写的发送者名（见下方“在 Dashboard 中回答问题”与新建任务）；workdeck 门户据此把这些消息显示成本应用的气泡、标明来自 TaskSteward Dashboard，用 `color`（workdeck DN005 §11.2，T378）。颜色是 TaskSteward 的主色，与设计文档 HTML 的 `--accent` 同一个常量（`tsw.host.workdeck.ACCENT`），用户在 T373 确认 |

   宿主相关的部分（解释器的选择、Windows 上的命令形式）见 [CC018 §2](claude-code/CC018-workdeck.md)。
2. 为什么由 workdeck 启动自己的实例，而不指向常驻服务：manifest 不能带凭据（workdeck 拒绝带 `token` 的 `url`），代理只能用启动地址中的一次性令牌登录；常驻服务的令牌只由用户在终端用 `tsw dashboard open` 生成、只存摘要（见上方“常驻服务”第 3 条），不能交给 workdeck。所以 workdeck 按 `spawn` 启动一个与终端运行的 `tsw status serve` 相同的实例：每次启动新令牌、任选端口、只监听回环地址，令牌只在 workdeck daemon 的内存中。它与常驻服务读同一个账本，按钮同样经 `status-app` 渠道写入；这是用户安装的程序按用户加入的插件配置启动的，不是会话替用户启动（workdeck daemon 不在宿主会话的环境中运行，上方第 2 条的拒绝照常生效）。
3. 为什么不是随产品的固定文件：解释器、产品检出与数据目录因机器而异；PATH 中的 `tsw` 垫片是脚本（Windows 上为 `tsw.cmd`），不经 shell 的 `spawn` 不能启动它。所以 manifest 由 tsw 在运行时按自己的解释器、检出与数据目录生成，三处提供同一份内容：
   - `GET /.well-known/workdeck-plugin.json`：终端运行的 Dashboard 与常驻服务都提供，用户运行 `workdeck plugin add http://127.0.0.1:<端口>/` 即可接入。与 `/healthz` 一样不需要令牌（`workdeck plugin add` 在登录之前读取它）、照常核对 `Host`、不带 CORS 头；内容只有上表的字段与本机路径，不含令牌与账本数据。
   - `tsw dashboard workdeck-manifest [--id <id>] [--out <文件>]`：输出同一份 manifest（JSON），`--out` 写成不带 BOM 的 UTF-8 文件供 `workdeck plugin add <文件>` 使用。只读、不需要 Dashboard 在运行；会话中可以运行，但不能用 `--out`（写文件不经宿主护栏的路径核对）。`--id` 在一台机器上接入多个数据目录时区分挂载名。
   - `tsw setup` 的可选步骤（DN009 §5）：本机有 `workdeck` 命令、用户同意时，安装脚本生成 manifest 并运行 `workdeck plugin add`。
4. 接入之后：门户为 TaskSteward 的会话显示标签（会话标签端点），标签链接打开单任务视图；Dashboard 页面上的会话链接经 `data-workdeck-session` 在门户中打开会话。workdeck 侧不需要为 tsw 做任何配置。
5. 契约：manifest 按 workdeck DN009 的规则只增不删，双方忽略不认识的字段；字段的值随安装变化（重新生成即可），`id` 默认 `tsw` 不变。

## 4. 经 workdeck 发到会话的消息（T332）

用户 2026-11-21 认定（T327 M-T327-5，原话见 DN008 §2 第 4 条）：workdeck 在安全边界之内，它代用户发来的消息应“尽可能和用户自己发的message同等待遇。不能建会话这种实在做不到的另说”。T327 的研究与实测（`runs/T327/a1/result.md` 第 2–4、6 节）给出了做法，本节是它的设计。

1. **识别**：依据宿主写下的消息来源，不看消息内容。宿主能把“workdeck 投递的消息”与“其他会话经工具发的消息”区分开时才适用；Claude Code 的依据与做法见 [CC018 §1](claude-code/CC018-workdeck.md)。正文自称“用户说”“经 workdeck”的其他会话消息不是用户的话（DN008 §9 第 7 条）。
2. **在 worker 会话中**：与用户在该会话中输入的话相同。宿主集成照常记为 `input.session_message`（DN016 §2），worker 用 `user_answer` 登记答复、用 `requirement_change` 登记需求变更（G-CHANGE）。宿主集成能从宿主记录中读出来源时，在消息之后追加一条观察事件 `input.session_message_via`（消息编号、`via: "workdeck"`），任务详情与偏好候选在这条消息旁注明“经 workdeck”（T338）；读不出时不注明：两者本来就同等对待，注明与否不影响登记答复与需求变更。worker 与主会话都以 hook 的记录为准：被记为 `input.session_message` 的消息就是用户的话，宿主把它显示为另一个会话的消息（Claude Code 附上“not typed by your user”）不是不登记或核验时质疑的理由；宿主的权限分类器按这种显示误拦登记时，按宿主的规则机制放行（Claude Code：CC008 §6 的“TaskSteward Worker Answer”，T343）。
3. **在主会话中**：按用户在主会话中说的话处理，包括受理与规划、验收与退回、取消、follow-up 转任务与驳回、派发、暂停与恢复、需求变更、答复转交来的问题、长期偏好与偏好候选、配置的授权与 DN015 §7 的维护。来源按主会话的规则由 agent 引用原话（DN008 §9 第 3 条）：渠道 `main-session`，另加 `via: "workdeck"`；`message_ref` 写 `workdeck:<主会话 ID>:<收到时的 UTC 时间>`。tsw 只核对 `via` 的取值（`workdeck`，以及 Dashboard「新建任务」投递到主会话的请求的 `dashboard`，DN026）且只与 `main-session` 同用，不核对消息本身（DN014 §1、DN008 §9）。
4. **宿主做不到的事**（“实在做不到的另说”）：
   - **新建会话**：宿主只允许在用户于宿主界面中输入的一轮里新建会话（Claude Code：CC010 §3 第 1 条）。由 workdeck 消息开始的一轮中派发时（包括这一轮中新受理的任务），有待命会话就投递（`attempt_deliver`）；否则认领一个备用会话（DN038）；都没有时不新建，任务留在就绪（STATUS 页显示“待启动”），回复中告诉用户：要新建会话，需要在宿主界面中说一句话，下一个这样的一轮按预启动处理。已经尝试而被宿主拒绝时，按 `attempt_reconcile`（`outcome: not_created`）对账，同样处理。宿主集成在一轮开始时看不出它由谁开始，到一轮结束时才能从宿主记录中读出（CC018 §1，T338）：按开始这一轮的消息的来源判断：来源不是用户在宿主界面中的输入（workdeck、其他会话、宿主的唤醒与定时提示）时，结束前不提醒预启动与启动例行会话；一轮中途注入的消息不改变这一轮由谁开始（T343）。`attempt_start` 的 `user_turn` 仍由主会话按宿主的规则如实填写，宿主的拒绝结果为准。
   - **修改宿主的设置与说明**：宿主不允许因会话间消息修改权限设置、宿主说明文件（Claude Code 的 `CLAUDE.md`）或宿主配置。重写这些文件的操作（DN015 §7 的 `host render`、DN009 的 `tsw setup install` / `uninstall`）在 tsw 层面接受经 workdeck 的确认，但仍请用户在宿主界面中确认或在终端运行。
   - 本来就只能由用户在终端运行的命令（DN015 §7 末段、DN021）照旧。
5. **宿主设置**：宿主对会话间消息有自己的放行设置时（Claude Code 的 `crossSessionInbound`，CC018 §1），由用户自己设置，主会话与 worker 不代为修改；安装与使用说明（README、CC009）写明。
6. **记账范围**：主会话登记的来源带 `via`。worker 会话中的消息与用户输入同样当场记为 `input.session_message`（宿主集成那时还读不到来源，CC018 §1），一轮结束时读出来源是 workdeck 的，追加 `input.session_message_via`（第 2 条）。它只是注明经由的观察事件：不改变任务状态，也不改变这条消息能否用来登记答复或需求变更；读不出来源（宿主没有记录、记录读不到）时不追加。用户 2026-11-22 选定这个做法（T338 M-T338-1）；T338 之前不记这类事件。
7. **运行中注入**：worker 正在运行时 workdeck 把消息注入当前一轮（门户的 steer 投递）。Claude Code 上宿主集成同样记录它，worker 在同一轮内拿到消息编号（T334 实测，[CC018 §1](claude-code/CC018-workdeck.md)）；其他宿主未验证。没有被记录的消息不能用来登记答复或需求变更，worker 在本轮结束后请用户重发，或由主会话登记。
