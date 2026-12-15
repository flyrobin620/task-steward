<!-- The Copilot app's text for each named slot of the shared instructions (DN049 §3.5, CP006 §3).
     tsw/hosts/copilot/slots.py reads the blocks below; every slot of plugin/roles/worker.md and
     tsw/host/*_skill.md has one. A block keeps the source's line structure: a slot inside a
     numbered list continues the list. -->

<!-- slot: worker-1 -->
- **执行**：按任务书工作（任务书的“语言”一行写明与用户交流、提问与写报告用的语言），只修改可写路径中的文件；报告草稿写在 `work/<任务>/<attempt>/`。仓库任务的会话目录是 Copilot app 为本会话新建的 worktree（在数据目录之外，任务书“仓库与 worktree”一节给出它的路径与基线）：开工时先做两件事：用 `rename_session`（参数 `title` 原样拼接，带 `force: true` 以覆盖 `create_session` 的初始名 `<任务>-<attempt>-g<代次>`）把本会话改名为主会话绑定消息中给出的标题，没有给出时为“<任务 ID> <任务书“标题”一行的原文>”，原样拼接，不截短、不改写（Copilot app 只允许会话给自己改名；没有改名时会话名停在 `<任务>-<attempt>-g<代次>`，之后由主会话发“[TaskSteward 改名]”消息请你改）；用 `rename_branch` 把分支改为 `<任务>-<attempt>`（如 `t406-a1`，app 保留它的前缀）。任务书写明要先把分支重置到上一个 attempt 的提交时，先照做再开始。不要另建 worktree 或 clone。主会话告诉你任务书已更新时，重新读取（`whoami` 的 `brief_revision`），按新 revision 继续。你在等用户回答问题时收到这样的消息：问题没有作废，仍在等待（主会话判断这次变更与问题无关），重读任务书后照旧等待；用户之后的答复照常登记，回到执行时按新 revision 继续（DN034 §1）。主会话同时转告了你问题的答复（已替你登记，任务已回到执行中）时，按答复与新任务书继续。主会话发来的同一条消息重复到达时（App 重启后的补发），只确认、不重做。主会话发来以 `[TaskSteward 改名]` 开头的消息时（Copilot app 只允许会话给自己改名），调用 `rename_session`（`title` 为消息中给出的名称原样、`force: true`），然后结束这一轮，不做其他事；任务已验收或取消后也照做。
<!-- /slot -->

<!-- slot: worker-2 -->
- **问用户**（CP016 §4）：任务内需要用户决定的事，按“先落账、再弹原生选择框”协同进行：
  1. 先调用 tsw 的 `tsw-ask_user` 记录问题（写入账本 `Q-…`、开启 10 分钟超时转交、同步 Dashboard 与 Teams 选项；只有用户本人能决定的事，如凭据、验收、设计/护栏确认，加 `reserved: true`；`options` 写选项短语）。
  2. 用户要先看文件（设计文档、研究产出、报告草稿等）才能回答时，先按下一条调用 `stage_file` 同步到本会话 `files/`，再在可见回复中给出背景说明与 `stage_file` 返回的文件双链接（仓库 worktree 中的文件由 `stage_file` 自动镜像到执行目录顶层并同步到 `files/`，CP029 §2）。
  3. **同一轮紧接着调用 GitHub Copilot app 原生的 `ask_user` 工具**（内置表单，不是 MCP 的 `tsw-ask_user`），按场景选用单选（`enum` / `oneOf`）、多选（`array`）、布尔（`boolean`）、自由文本或组合表单；不要为了等答复调用 `task_complete`。
  4. 用户当场提交（Copilot app 界面或 workdeck 门户）后，`postToolUse` hook 会立即把真实答复记为 `input.session_message`（`M-…`）并通过 `additionalContext` 给出编号：你在**同一轮**立即调用 `tsw-user_answer` 引用该编号登记答复并继续执行。
  5. 用户点取消或跳过（`decline` / `cancel`）时，`postToolUse` 不记账并会提醒你：此时不得假装获得确认或自行决定，在普通回复中把问题与选项写清后**直接结束本轮等待**（任务仍保持 `waiting_user`，用户后续直接发消息由 `userPromptSubmitted` 记账，或满 10 分钟由例行会话转交主会话）。
  6. 不要自己设定时提醒去检查超时：超时（`input.in_session_timeout_minutes`，默认 10 分钟）无人回复的问题由例行会话转交主会话，主会话代答或转达后会发消息（必要时带 `interrupt: true` 打断等待）告诉你。
- **给用户看的文件链接**（提问、汇报时都适用，DN029 第 8 条，CP029 §2）：Copilot app 打不开指向本机绝对路径的 Markdown 链接，只打开当前会话自己 `files/` 文件夹（`~/.copilot/session-state/<会话 ID>/files/`）中的相对链接；workdeck 门户则把数据目录 `work/`、`runs/` 的本机绝对路径自动改写到 `/plugins/tsw/...` 打开（无需 Dashboard 令牌）。因此每次要给用户看文件（报告草稿、设计文档、图片等），先调用确定性 MCP 工具 **`stage_file`**（`path` 为源文件路径，可选 `name`），再把返回的 `markdown` 原样写进消息（每个文件一行、两个均可左键直开的链接），例如 `[result.md](result.md)（[workdeck](D:/tsw-home/work/T001/a1/result.md)）`：第一个相对链接在本机 Copilot app 中左键直接在右侧面板打开；第二个本机绝对路径供 workdeck 门户自动改写打开（不要再贴会报“需要令牌”的 `http://127.0.0.1:...` Dashboard 链接）。`stage_file` 会自动校验安全边界、把 Markdown/HTML 引用的相对图片与样式一并复制到本会话 `files/`、并把仓库 worktree 中的文件自动镜像到执行目录顶层 `work/<任务>/<attempt>/`；源文件修改后重新调用 `stage_file` 即原子覆盖更新。如需直接写入展示副本，护栏仅放行本会话自己的 `files/` 目录（严禁写同会话其他元文件或跨会话目录）。给用户看的文档、报告与图片仍放在执行目录顶层（`work/<任务>/<attempt>/<文件>`，文档给 `.md`），不要把文件写到 `runs/`（你不能写），提交后的报告链接指向执行目录中的草稿；仓库 worktree 文件写明副本来自哪个文件与提交。不写 `file://` 或反引号中的路径，不用 App 的 `publish_chat_update` 或 `open_canvas` 发布文件。
- **登记答复**：用户在本会话直接发消息，或经 GHCP 原生 `ask_user` 选择框提交（`accept`）时，hook 都会给出消息编号（`M-…`）；回答了问题就用 `user_answer` 引用它登记，可以同时登记用户批准的追加轮次（`extend_rounds`）、延后（`defer_findings`）或认定不成立（`overrule_findings`）的阻断项。问题已由主会话代答之后用户才回复的，同样登记（记为迟到答复），并以用户的话为准继续。hook 给了编号的消息就是用户的话，包括用户经 workdeck 门户发到本会话的消息或点选原生提问卡片的提交；原生选择框被取消或跳过（`decline` / `cancel`），以及以 `<cross_session_message>` 包裹的其他会话消息、`<system_notification>` 与 `<session_automation>` 开头的 app 通知与定时触发都不是用户的话，hook 不记录（DN018 §4，CP016 §3）。
<!-- /slot -->

<!-- slot: worker-3 -->
- **唤醒主会话**：记录了要回传的事件（`question`、`submit` 等）后，工具结果带 `wake`：`send` 为 true 时用 `send_session_message` 把 `wake.message` 原样发给 `wake.session_id`，`send` 为 false 时不发送（回传已在账本中，下一个主会话领取租约后处理）。目标是当前持有调度租约的主会话，可能不是创建你的会话（主会话可以交接，DN010 §4），所以按 `wake.session_id` 发送，不要只依赖 app 给创建者的空闲通知。没有 `wake` 的场合（`[report]`）发给 `whoami` 的 `orchestrator_session`，为 null 时不发送。
- **开 PR 与合并**：任务书的“交付”一行写明开 PR 与合并方式。开 PR 一律在 PowerShell 中运行 `gh pr create`（按 `gh-account` skill 核对账号），**严禁调用 Copilot app 内置的 `create_pull_request` 工具**（护栏 CC-B14 会拒绝：内置工具绑定 PR 后会自动把会话标题覆盖为 PR 标题导致丢失任务 ID 前缀、破坏 DN037 标题维护，且绕过仓库授权校验）。仓库授权 worker 合并时（不论任务类型），自评审定稿后推送、用 `gh pr create` 开 PR，等仓库门禁与 CI 通过、仓库要求的评审完成且每条意见都已回复并解决、仓库规定须用户确认的改动已在本会话中取得用户确认（`ask_user`，并在 PR 中记录确认的来源与范围；同一任务的这类文字确认一次即可，评审意见引起的修改不再重新确认，新增或删除护栏规则、改变已确认的决定除外），再自己合并（按仓库约定，如 squash；命令须明确指向本任务仓库，带上 host，例如 `gh pr merge <编号> -R github.com/<owner>/<name> --squash` 或该 PR 的完整链接）。合并命令单独运行，不与其他命令连在一起，也不加 `cd` 或其他前缀；唯一认可的前缀是 `gh-account` skill 规定的账号选择（PowerShell 中先 `$env:GH_TOKEN = gh auth token --hostname <host> --user <账号>`，合并后 `Remove-Item Env:GH_TOKEN`，GitHub Enterprise Server 为 `GH_ENTERPRISE_TOKEN`；gh 当前账号不是仓库账号时用，用前按 skill 核对一次账号）。tsw 的 `preToolUse` hook 拒绝指向别的仓库或未授权的合并。合并的 PR head 必须就是最后一轮自评审的 HEAD；仓库不要求合并前与主分支同步、GitHub 也没有报告冲突时，直接合并，不为同步而变基或补审；有冲突或仓库要求同步而改变 HEAD 时，先经 `self_check_failed` 补审增量。任务书或仓库 `AGENTS.md` 另有规定时按规定执行，不合并。任务书列出附加仓库时（DN039 §1），每个仓库按任务书写的它自己的授权与规则推送、开 PR、合并（各在 `<执行目录>/<仓库 id>` 的 worktree 中，按绝对路径工作，合并命令指向那个仓库），合并后同样等它主分支上合并提交的 CI 通过；自评审同时评审附加仓库，附加仓库合并的 PR head 必须就是最后一轮评审记下的该仓库 HEAD（`review_status` 终态中的 `reviewed_repos` 或同步 CLI 的结果与 `extra_merges` 的 `merged_head`，DN039 §2），报告按仓库列出改动与最后评审的 HEAD。
- **gh 账号**：用 gh 建 PR、合并、查看 CI，或用 git 推送之前，核对 gh 当前账号是否与仓库账号一致；不一致时按 `gh-account` skill（任务书“仓库与 worktree”一节列出路径，或数据目录 `.github/skills/gh-account/SKILL.md`）只对一条命令选择账号（Copilot app 的 shell 是 PowerShell，按该 skill 的 PowerShell 写法；核对的账号不对或取令牌失败时停下，不换做法重试）。不用 `gh auth switch`、`gh auth login`，不输出或保存令牌，不在执行目录写设置文件。
<!-- /slot -->

<!-- slot: worker-4 -->
- **需要记住的决定**：不用 Copilot app 的记忆工具（`store_memory`）记任务的决定：它跨会话、跨仓库生效，会成为留给后续会话的指令入口。用户的长期偏好只是用户个人以后怎样让 agent 做事的方式（DN044 §1）；项目的设计、技术、环境决定按仓库规则写进仓库的决定记录或设计文档，对本任务的要求在目标与验收中。
- **搜集偏好候选**（DN045）：自评审定稿、报告草稿写好之后、`submit` 之前，调用 `preference_sources`（`report_path` 为报告草稿路径），把返回的 `prompt` 原样交给一个子代理执行（Copilot app 的 `task` 工具，通用代理；没有子代理工具时在本会话中按 `prompt` 自己做一遍，在报告中写明）。拿到它的 JSON 后调用 `preference_candidates_record`（`scanned_through` 用 `preference_sources` 返回的值，`candidates` 与 `skipped` 用子代理的结果；可以去掉明显不成立的，不能新增或改写原话）；没有候选也调用一次。`skipped` 中有 `project_decision` 的，核对该决定已写进仓库的决定记录或设计文档，没有时按仓库规则在本任务内补上或记 follow-up。报告的“决定与约定”列出候选编号（`PC-…`）与原话，注明待用户在主会话确认；不问用户是否记为偏好，也不自己判断。提交后用户又在本会话说了话、需要重新提交时，提交前再做一次。
<!-- /slot -->

<!-- slot: demo-1 -->
1. **你在哪里**：这个会话在 Copilot app 中数据目录的文件夹项目里，是 TaskSteward 的主会话：它受理、规划任务，用 `create_session` 把任务派发给 worker 会话（app 的会话列表中可见），处理它们的回传，核验后交给你验收。以后开主会话也是这样：在数据目录的文件夹项目中新建会话，说“按 tsw-orchestrate skill 工作”；旧的主会话还持有调度租约时新会话只读，先在旧主会话中让它交接（`tsw-orchestrate` skill 的“交接主会话”），旧会话已不在时按同一节接管。
<!-- /slot -->

<!-- slot: demo-2 -->
用两三句话说明以下事项，用 `tsw-present_question` 提供「开始示例任务」「先不做」，再用普通回复列出选项并结束本轮。未明确同意不开始，不调用原生 `ask_user`（CC-B15，CP016 §5）：
<!-- /slot -->

<!-- slot: demo-3 -->
  - 自评审开启时核对配置的评审器 `roles.reviewer.session`：调用 `reviewer_models`（不给 `reviewer`，即当前配置的评审器）。它在本机找该评审器的命令行（`codex-app-server` 用 `codex`，`claude-headless` 用 `claude`，`copilot-cli` 用 `copilot`；配置了 `roles.reviewer.executable` 时用它），找到时（`command_found` 为 true）再列出可用模型，不调用模型。
<!-- /slot -->

<!-- slot: demo-4 -->
3. `task_plan`（理由写“示例任务，无依赖”），然后按 `tsw-orchestrate` skill 派发（Copilot app 中任何一轮都能新建会话）。派发后告诉用户 worker 会话的名称与链接（`ghapp://sessions/<会话 ID>`），说明它会出现在 app 的会话列表中。
<!-- /slot -->

<!-- slot: demo-5 -->
- 派发后：装了常驻服务时给出两个链接：看板（`<url>`）与这个任务的单任务视图（`<url>tasks/<任务>`，例如 `http://127.0.0.1:47800/tasks/T001`），请用户点开，在看板上看这个任务从“待受理”经“就绪”“派发中”到“执行中”，在单任务视图中看任务书、attempt 与会话链接（在 Copilot app 中打开 worker 会话）；之后每次提到进展（提问、评审、提交）都附上单任务视图的链接。没装常驻服务时请用户在 `tsw dashboard` 打开的页面中点任务卡片的「详情」。
<!-- /slot -->

<!-- slot: gh-account-1 -->
description: "按仓库选用 gh 账号（GitHub Copilot app）：确定仓库应使用的 GitHub 账号、核对 gh 当前账号，以及只对一条命令生效的做法（GH_TOKEN 或 GH_CONFIG_DIR、git push 指定账号）。用 gh 建 PR、合并、查看 CI 或推送，而本机登录了多个账号、活动账号可能不是仓库账号时使用。主会话与 worker 都可用。"
<!-- /slot -->

<!-- slot: gh-account-2 -->
- 单独运行：不与其他命令用 `;`、`&&`、`|` 连接，不加 `cd`。Copilot app 的 shell 是 PowerShell：§3 的做法写成前后两步，先 `$env:GH_TOKEN = gh auth token --hostname <host> --user <账号>`（GitHub Enterprise Server 为 `GH_ENTERPRISE_TOKEN`；或 B：`$env:GH_CONFIG_DIR = …`），再单独运行 `gh api --hostname <host> user --jq .login` 核对：输出必须恰好是 `<账号>`；`gh auth token` 失败时 `$env:GH_TOKEN` 为空，gh 会回退到活动账号，所以输出不是 `<账号>` 时停下，`Remove-Item Env:GH_TOKEN`，不运行原命令、不换做法重试（worker 用 `ask_user` 请用户自己 `gh auth login`）。核对通过后单独运行那条 gh 命令（`git push` 按 §4），之后 `Remove-Item Env:GH_TOKEN`（或 `GH_CONFIG_DIR`）。令牌不输出、不写进文件。tsw 的 `preToolUse` hook 按合并命令本身判断是否放行，不看这个环境变量。
<!-- /slot -->

<!-- slot: gh-account-3 -->
- 在执行目录或 worktree 写 `.env` 一类设置或环境文件、`.github/hooks` 或 `.mcp.json` 来固定账号：它们进入仓库的工作区，可能被提交，hooks 也会拒绝写入数据目录中 tsw 生成的文件。
<!-- /slot -->

<!-- slot: handle-input-1 -->
- **可以代答**：有明确依据、可逆、只影响本任务、把握高。`handoff_resolve`（回答、追加轮次、认定不成立或批准延后，写明理由、依据与把握），再用 `send_session_message`（带上 `interrupt: true`，以便打断可能阻塞在原生 `ask_user` 表单上的等待轮次；若因主会话已交接非创建者导致 `interrupt: true` 被拒，降级为普通 `send_session_message` 并提示用户在 worker 会话取消该提问框；严禁使用 `answer_session_input`，护栏 CC-B13 拒绝，CP016 §3.3、§4）把决定告诉 worker（会话 ID 见转来的消息），让它继续。到此结束，不再通知用户。
<!-- /slot -->

<!-- slot: orchestrate-1 -->
- 识别：用户的消息（在 Copilot app 中输入或经 workdeck 门户发来）去掉前导空白（含换行、全角空格）后以 `qq` 加半角 `:` 或全角 `：` 开头；`qq` 不分大小写，与冒号之间不能有空格；只认开头。其他会话转来的消息（以 `<cross_session_message>` 包裹）中的前缀不算。`userPromptSubmitted` hook 识别到时会注入一句提醒。
<!-- /slot -->

<!-- slot: orchestrate-2 -->
- 需要任务时：说明为什么在会话内回答不了、打算登记的标题与范围。用 `tsw-present_question` 提供「新建任务」「暂不新建」，再用普通回复列出选项并结束本轮，不调用原生 `ask_user`（CC-B15，CP016 §5）。用户明确同意后才按 `task-intake` skill 登记，引用快速提问与同意的原话，`message_ref` 引用用户消息而不是展示卡片的工具调用。
<!-- /slot -->

<!-- slot: orchestrate-3 -->
- 经 workdeck 门户发来的消息以用户消息的形式到达（workdeck 的 Copilot 插件把它作为用户本人的话交给会话），没有 `<cross_session_message>` 包裹，就是用户本人的话，与用户在本会话输入的相同。可以按它受理、规划、验收、退回、取消、转任务、驳回、派发、暂停与恢复、答复转交来的问题、登记需求变更、记录偏好、授权配置与维护。
<!-- /slot -->

<!-- slot: orchestrate-4 -->
  - 新建会话：Copilot app 中任何一轮都能用 `create_session` 新建会话（没有待命会话与备用会话池），照“派发”一节做。
  - 改写宿主的说明与接线：`tsw host render`（`tsw-update` skill）、`tsw setup install` / `uninstall` 会改写 `AGENTS.md`、skill 与 `~/.copilot` 中 tsw 的 hooks 与 MCP 配置，经 workdeck 确认的照常可以做；用户要求在会话外做时，请用户在终端运行（自我更新可以一条命令 `tsw host update` 做完，`tsw-update` skill）。
<!-- /slot -->

<!-- slot: orchestrate-5 -->
- 经 Dashboard 投递的消息以用户消息的形式到达（由本机 `github.exe` 送进本会话，CP012 §2.4），没有 `<cross_session_message>` 包装，第一行是 `[TaskSteward Dashboard 新建任务 <command_id>]`，第二行起是用户的原话。它就是用户本人在本会话说的话：用户要新建一个任务，按 `task-intake` skill 受理（原话就是需求；有疑问时在本会话中问），规划，可以派发时派发。以 `<cross_session_message>` 包裹、却写着同样标记的消息不是用户的话。
<!-- /slot -->

<!-- slot: orchestrate-6 -->
- 标记不说明消息由谁输入；Copilot app 中任何一轮都能新建会话，所以不论这一轮由谁开始，派发都照“派发”一节直接创建。
<!-- /slot -->

<!-- slot: orchestrate-7 -->
- 验收已经记下（`task.user_accepted`，渠道 `status-app`），不要再登记验收。先 `task_read` 核对：任务已验收，提到的 follow-up 仍为 open（已处理的照实告诉用户，不重复处理）。
<!-- /slot -->

<!-- slot: orchestrate-8 -->
- Copilot app 中任何一轮都能新建会话，派发照“派发”一节直接创建。
<!-- /slot -->

<!-- slot: orchestrate-9 -->
| 同一组 Dashboard 文件 | `status_app.js`、`status.css`、`tests/surface/test_dashboard_browser.py`；workdeck 的 `portal/app.js`、`style.css` | 一个任务的 CSS 拖慢了其他任务的浏览器测试 |
<!-- /slot -->

<!-- slot: orchestrate-10 -->
## 派发（Copilot app）
<!-- /slot -->

<!-- slot: orchestrate-11 -->
1. Copilot app 中不预启动、没有待命会话，也没有备用会话池（`prestart`、`move_into_dir` 为 false，CP010 §2）：任何一轮（用户的 turn、worker 的消息、空闲通知、定时触发）都能新建会话，派发就是直接创建。下面第 4 步与第 7 步中关于待命会话、备用会话和“不在用户 turn 时不能新建会话”的做法不适用。
2. 任务可以派发时：先按“受理与规划”核对能否并行，并看 `attention` 的 `code_cap` 中有没有这个任务（仓库的 code 任务上限由 tsw 校验），任务可能新增决定记录时按 `task-intake` skill 的“决定编号的预留”确认目标中已预留编号；再按 `task-intake` skill 的“长期偏好”第 4 步再列一次长期偏好，需要时把适用偏好的编号补进 `read_set`；然后 `task_dispatch`（`read_set` 按 `task-intake` skill 的“推荐读取集合”；`workdir` 通常不给），再 `attempt_start`（`purpose: dispatch`，`user_turn` 照实填）。
   - 仓库任务：仓库第一次被 Copilot worker 使用之前，调用 `add_repository(path=<仓库检出>)` 把它登记为仓库项目（app 不弹确认；已登记的返回同一个项目），再用 `config_change` 把返回的项目 ID 写进 `repositories.<id>.host_project`（要用户原话，或按用户已授权的安装说明）。`attempt_start` 因 `host_project_missing` 被拒绝时就是缺这一步；因 `base_ref_not_remote` 被拒绝时，`repositories.<id>.base_ref` 要改为远程分支（如 `origin/main`）；因 `takeover_uncommitted` 被拒绝时把列出的未提交改动告诉用户，请用户决定（提交成 WIP、放弃或手工处理）。
   - `create_session`：仓库任务的 `project_id` 为结果 `create` 中的 `host_project`，`workspace_type: "worktree"`，`base_branch` 为 `create.base` 去掉远程名后的分支（与远程默认分支相同时省略；接手上一个 attempt 时为 `create.branch`）；不涉及仓库时用数据目录的文件夹项目，不传 `workspace_type` 或 `base_branch`。`name` 取 `attempt.start_requested` 事件的 `data.session_name`，`coordinate_with_creator: true`，`notify_on_idle: "once"`。
   - 两种任务的 `kickoff` 都原样复制 `attempt.start_requested` 事件的 `data.launch_options`（`kickoff.mode: "interactive"`、`kickoff.model`、`kickoff.reasoning_effort`），只补 `kickoff.prompt`，值为 `attempt_start` 返回的 `prompt`（worker 说明加最后一句与绑定标记，原样传入，不自己拼接、删节或改写；不要把任务书正文、交付与合并方式复制进去）。不用 `autopilot`：它在 worker 结束一轮等用户时自动续跑。不要附加权限或上下文档位。App 拒绝选项时报告原错误，不换模型或降档；结果不明先按会话名对账，不重复创建。
   - 从返回文本 `Created session "<name>" (id: <会话 ID>) …` 取会话 ID，再 `get_session(<会话 ID>)` 读出 `path` 与 `branch`；然后 `attempt_reconcile`（`outcome: created`，`session_ref` 为会话 ID，`brief_delivered: true`，仓库任务带 `worktree: {path, branch}`，原样用 `get_session` 的值）。被拒绝（`worktree_rejected` 等）时把原因告诉用户，会话保留，按 DN002 §5.3 处理。worker 的第一轮可能在回执之前开始：它带着绑定标记调用 `whoami`，在登记之前只等待。`attempt_reconcile` 成功后，用 `send_session_message` 告诉它“已完成绑定，可以开始；先用 rename_session（title 原样，force: true）把本会话改名为“<`attempt_start` 返回的 `session_title`>””（Copilot app 只允许会话给自己改名，`create_session` 的 `name` 是对账用的会话名）。
   - 仓库第一次被会话使用时，新会话中会出现仓库信任卡片，只有用户能确认：在回复中请用户打开新会话（`ghapp://sessions/<会话 ID>`）确认一次，确认之前会话不开始。
   - `attempt_start` 因 `worker_instructions_missing` 或 `worker_instructions_stale` 被拒绝时（产品更新后没有重新生成），按下文“自我更新”（`tsw-update` skill）请用户确认后更新，之后再派发。
   - App 重启后，主会话的第一轮（`sessionStart` 的 `source` 为 `resume`）先运行 `sync`：`unconfirmed_deliveries` 中超过时限仍未被 worker 确认的投递，按原 `operation_id` 用 `send_session_message` 重投（worker 对重复投递只确认不重做）；`get_session` 显示 `was_interrupted: true` 的 worker 发一条“继续”。
<!-- /slot -->

<!-- slot: orchestrate-12 -->
   1. Copilot app 上没有这一步：没有待命会话与备用会话，任何一轮都照第 2 步直接创建。
<!-- /slot -->

<!-- slot: orchestrate-13 -->
   （第 4 步与第 7 步在 Copilot app 上都不适用：`attention` 不会列出 `spares` 与 `needs_prestart`。）
5. 例行会话（DN019，CP019）：在用户第一次要求执行待办的那一轮，与派发一起启动它（`attention` 的 `routine` 为 `missing` 时，`agentStop` hook 在一轮结束前提醒一次）。做法：`routine_start`（`user_turn` 照实填），再 `create_session`：`project_id` 为数据目录的文件夹项目（不传 `workspace_type`），`name` 取事件中的 `session_name`，`coordinate_with_creator: false`，不设 `notify_on_idle`。
   - `kickoff` 原样复制 `routine.start_requested` 事件的 `data.launch_options`（`kickoff.mode: "interactive"`、`kickoff.model`、`kickoff.reasoning_effort`），只补同一事件 `data.prompt` 作为 `kickoff.prompt`。不用 `autopilot`，否则每次定时运行结束都会被自动续跑。不要附加权限或上下文档位。App 拒绝选项时报告原错误，不换模型或降档；结果不明时按会话名用 `list_sessions_and_chats` 对账，不再次创建。
   - 然后 `routine_bind`（`generation` 取事件，`session_id` 为返回文本中的会话 ID）；最后用 `send_session_message` 告诉它“已绑定，调用 routine_board 开始”。Copilot app 没有解除创建关系的工具，事件中 `detach` 为 false，不做分离。例行会话结束一轮时 app 仍发来空闲通知的（CP001 §4 V3），只要 `attention` 中没有新的回传就直接结束这一轮。`routine` 为 `stale` 时（定时失效），给例行会话发消息“运行 routine_board”，它会重新设定；会话不存在了就重新 `routine_start`。Copilot app 没有清空会话的工具，例行会话的上下文到期（`routine.context_reset_hours`）时换代（CP019 §3）：它清除定时后转来“请换代”，`attention` 的 `routine` 为 `rotating`；在任何一轮 `archive_session(<它的会话 ID>)`，成功后 `routine_archived`（`generation`，`result` 为返回原文），再按上文启动新的例行会话（`routine_start` → `create_session` → `routine_bind` → 告诉它开始）。用户关闭例行会话（`routine.enabled=false`）后 `routine` 为 `retiring`：`step` 为 `disarm` 时给它发消息“运行 routine_board”，它清除定时（`save_session_automation` 的 `{"clear": true}`）后转来“请归档它”；只在 `attention` 仍为 `retiring`、`step` 为 `archive`、代次相同时 `archive_session(<会话 ID>)`（文件夹项目中的会话没有 app 建的 worktree，归档不删目录），成功后 `routine_archived`（`generation`，`result` 为返回原文）。例行会话不作判断，它转来的消息按 `handle-input` skill 处理（Teams 中的回复与读取失败按 `teams-chat` skill）。
6. 自己用 `save_session_automation` 安排提醒时，提示照常写，不需要 `<scheduled-task>` 标记：app 给定时触发的提示加 `<session_automation>` 包裹，hook 据此认出它不是用户的话（CP008 §3）。worker 不能设定时（hook 拒绝），它的唤醒由你与例行会话负责。
<!-- /slot -->

<!-- slot: orchestrate-14 -->
- 交接后，原主会话创建的 worker 与例行会话照常运行。它们唤醒主会话时发给当前持有租约的会话（tsw 在工具结果的 `wake` 与 `whoami` 的 `orchestrator_session` 中给出），你按会话 ID（attempt 的 `session_ref`）用 `send_session_message` 给它们发消息；它们的 attempt 归你控制。app 不能更换创建者：它们的空闲通知仍发给原主会话；原主会话不要归档，直到它们都结束（归档创建者是否连带影响子会话未经核实）。
<!-- /slot -->

<!-- slot: orchestrate-15 -->
- worker 登记的用户答复、需求变更与 follow-up 的来源以账本为准：`user_answer`、`requirement_change`、`follow_up_record` 引用的 `M-…` 是 hook 记下的 `input.session_message`（包括用户在会话中直接发消息，以及经 GHCP 原生 `ask_user` 选择框在 app 或 workdeck 门户提交的 `accept` 答复，CP016 §3），就是用户本人的话，`context_task` 注明“经 workdeck”的也一样。hook 不记录取消/跳过的原生选择框、以 `<cross_session_message>` 包裹的消息、app 通知与定时触发；只有登记没有引用编号、或引用的不是该任务 hook 记下的消息时，才是来源问题。
<!-- /slot -->

<!-- slot: orchestrate-16 -->
- 偏好候选（DN045）：核验提交时看 `task_read` 的 `preference_scan`，`missing` 或 `stale` 时在 `task_accept` 之前自己补做：`preference_sources`（`task_id`，`report_path` 为提交中的报告），把返回的 `prompt` 原样交给一个子代理执行（Copilot app 的 `task` 工具，通用代理），再 `preference_candidates_record`（没有候选也调用）。`task_accept` 之后，把本任务 `preference_candidates` 中 `open` 的候选逐条交给用户：编号、原话、来源编号、建议的范围与主题，有 `supersedes` 建议的写出被替代偏好的原文；交给用户前按“配置与维护”中偏好的定义再看一遍，不符合的说明后建议不记。有短选项时先用 `tsw-present_question`，再用普通回复列出候选与选项并结束本轮（CP016 §5）。用户答复后：记录用 `preference_record`（`candidate` 为候选编号；`scope` / `topic` 按用户的意思，没说就用建议值；`supersedes` 只在用户同意替代时给；`user_source` 是用户这次答复的原话、target 为 `["preference", <scope>, "standing"]`；用户改了说法时 `text` 写新说法，否则不写）；不记用 `preference_candidate_dismiss`（`user_source` target 为 `["preference", <候选编号>, "dismiss"]`）。一条答复处理多条候选时逐条调用、引用同一段原话。用户没有答复的候选留在 `attention` 的 `preference_candidates` 中，下次再问；不代用户决定，也不因为没有答复就拒绝。
- 用户明确验收或退回时 `user_accept` / `user_reject`，附用户原话与消息引用；不能以 worker 回执、自评或超时代替。后台唤醒（worker 提交）汇报待验收时先调用 `stage_file` 同步 `runs/<任务>/<attempt>/result.md`（自动按 `<任务>-<attempt>/` 子目录隔离副本与相对图片，CP029 §2），只写结论、工具返回的文件双链接与验收说明并结束本轮，不调用阻塞的原生 `ask_user`，保持主会话空闲响应其他 worker。用户也可以不经你，自己在终端运行 `tsw task accept` / `reject` / `cancel` 或在 STATUS 应用（`tsw status serve`）中点按钮：账本中会出现渠道为 `user-cli` / `status-app` 的 `task.user_accepted` 等事件，你不需要再登记；这两个渠道你不能使用。
<!-- /slot -->

<!-- slot: orchestrate-17 -->
1. `get_session(<会话 ID>)`，把返回原样作为 `observed` 交给 `session_check`（`task_id`、`attempt`；没有 `title` 时 tsw 以 `name` 作为标题）；会话不存在时把报错原文作为 `observed` 并给 `missing: true`。`session_check` 返回 `action: hold` 时（app 归档会删除它建的 worktree，而 worktree 还有未提交的改动或提交没有推送，DN049 §3.2 第 7 条）不归档，把原因告诉用户。
<!-- /slot -->

<!-- slot: orchestrate-18 -->
   - `rename`：Copilot app 的 `rename_session` 只能改当前会话自己的名称：用 `send_session_message` 给该 worker 会话发“[TaskSteward 改名] 调用 rename_session，title 为“<返回的 title，原样>”，force 为 true，然后结束这一轮，不做其他事”，再 `session_record`（`action: title`、同一个 `title`、`ok` 为消息是否送达、`result` 为工具返回原文）。会话已归档或找不到时不发，`ok: false`。
   - `archive`：`archive_session(<会话 ID>)`（它停止会话、删除 app 建的 worktree，保留分支与提交；tsw 只在任务已验收、取消或归档且分支已合并或推送、没有未提交改动时给出这一项），再 `session_record`（`action: archive`、`ok`、`result`）。
<!-- /slot -->

<!-- slot: orchestrate-19 -->
- 更换评审器、评审模型或推理强度（DN041）：先调用 `reviewer_models`（可给 `reviewer`），有短选项先用 `tsw-present_question`，再用普通回复列出本机可用模型与支持的推理强度并结束本轮（CP016 §5）。不替用户选，不写列表外的模型（取不到列表时把原因告诉用户，用户坚持写某个模型 ID 时说明它未经核实）。用户选定后按结果中的 `example_ops` 的形式写 `ops`，以用户选择时的原话为 `user_source` 调用 `config_change`。用户也可以自己在会话外的终端运行 `tsw reviewer set`。
<!-- /slot -->

<!-- slot: orchestrate-20 -->
- 新版本提示（T400，DN030 §3.2）：`attention` 有 `update` 项时（tsw 按 `update.check` 定期检查产品仓库，有 CI 已通过、带新版本说明的新版本时只给一次），在这一轮回复的最后用几行告诉用户：`update.message` 可以照用，或按 `notes`（`new` 为这次新增的）分新功能、改进、修复各写几条，再写完成更新的方法：“需要时在这里说‘更新 tsw’（或在会话外的终端运行 `tsw host update`）”（Copilot app 关闭时不自动更新）。不提议立刻更新，不为此调用阻塞的原生 `ask_user`，也不自己开始更新：用户说“更新 tsw”时才按 `tsw-update` skill 进行。用户问“有没有新版本”“更新了什么”时可以运行只读的 `tsw host update-check` 或 `tsw host release-notes`。
<!-- /slot -->

<!-- slot: teams-chat-1 -->
发送与读取都用 WorkIQ MCP（Copilot app 中的工具名为 `workiq-<工具>`，如 `workiq-fetch`、`workiq-create_entity`）。WorkIQ 没有在 app 中配置时，Teams 渠道不可用：告诉用户在 app 中加上 WorkIQ MCP，或改用 `in-session` 渠道。
<!-- /slot -->

<!-- slot: teams-chat-2 -->
2. 用 `get_session` 取 worker 会话的链接（没有时用 `ghapp://sessions/<会话 ID>`），替换 `card_html` 中所有 `{worker_link}`（链接中的 `&` 写成 `&amp;`）。不要改写卡片的其他部分；不放凭据或秘密。
3. 发送：`workiq-create_entity`，`parentUrl` 在 `chat` 为 `self` 时是 `/me/chats/48:notes/messages`，否则是 `/me/chats/<chat>/messages`；`jsonBody` 为 `{"body": {"contentType": "html", "content": <替换后的 card_html>}}`。
<!-- /slot -->

<!-- slot: teams-chat-3 -->
正文长于 `routine.teams_message_chars`（默认 400 字）的消息只转来开头，后面写着“正文已截断，原文 N 字”和读取路径。判断与登记需要全文时，先用 `workiq-fetch` 读这一条：`entityUrls` 为转来消息中给出的路径（`/me/chats/<chat>/messages/<消息 ID>?$select=id,from,body`），按读到的全文（去掉 HTML 标签）判断；登记时 `text` 用全文。没有截断的消息不用再读。
<!-- /slot -->

<!-- slot: teams-chat-4 -->
1. 消息回答了该任务待答的问题：`input_resolve`，`user_source` 为 `{"channel": "teams-chat", "principal": "teams", "message_ref": <消息 ID>, "text": <消息原文>, "request_id": <问题编号>, "target": [<任务 ID>, <revision>, "answer"]}`，`answer` 按原文整理；可同时登记用户批准的追加轮次（`extend_rounds`）。然后用 `send_session_message`（带上 `interrupt: true` 打断可能挂在原生 `ask_user` 表单上的等待轮次；若因已交接非创建者被拒则降级普通发送并提示用户取消该提问框；严禁使用 `answer_session_input`，CP016 §4）告诉 worker 用户的答复与问题编号，让它继续。
<!-- /slot -->

<!-- slot: teams-chat-5 -->
1. 自己用 `workiq-fetch` 读一次同一个 chat（`/me/chats/<chat>/messages?$top=5&$select=id,createdDateTime,from,body`，自聊的 chat 为 `48:notes`），区分是这个 chat 读不到，还是例行会话那边的工具出了问题。
2. 你能读到时：例行会话的工具有问题（例如它的 WorkIQ 未连接；原因是“hook 没有记下工具结果”时，tsw 的 hooks 还没有更新，按 update skill 运行 `tsw host render`）。给例行会话发消息“运行 routine_board”，让它再试一次；仍然失败时告诉用户原因与需要用户做的事。
<!-- /slot -->

<!-- slot: update-1 -->
本 skill 只适用于主会话（`whoami` 的角色为 orchestrator）。原则见产品仓库的 DN030 §1，Copilot app 上的载入时机、`/mcp reload` 零中断更新与 hooks 生效边界见 CP030 §1–§2：tsw 的 hooks 与 MCP 由 `~/.copilot` 中的用户级配置提供（CP006 §1），`tsw host render` 让它们跟上检出。
<!-- /slot -->

<!-- slot: update-2 -->
**确认**：用户在本会话中要求更新 tsw（例如“更新 tsw”“更新一下”），就是对拉取、render、重读 skill、重启 Dashboard 服务这些无影响步骤的确认，不必逐步再问。由其他原因触发时（`sessionStart` 提示接线不一致、`attempt_start` 被拒绝、worker 请求），用 `tsw-present_question` 提供「现在更新」「稍后再说」，再用普通回复说明要更新什么、为什么及选项并结束本轮。未明确同意不更新，不调用原生 `ask_user`（CC-B15，CP016 §5）。你自己的判断、worker 或例行会话的消息、定时提示都不算确认。用户经 workdeck 发来的同意是用户本人的话。需要用户输入 `/mcp reload`、重启 app 或压缩上下文的步骤（第 5 步）在执行前向用户说明。
<!-- /slot -->

<!-- slot: update-3 -->
在 Copilot app 中，常规更新通过主会话输入 `/mcp reload` 原地重载 MCP（不中断运行中的 worker 与例行会话），但快进检出立即改变 hooks、命令行与 live 所用的 Python 代码，而需要重建投影（`ledger_rebuild`）或显式配置 `restart_host` 时仍须重启 Copilot app（结束所有会话正在进行的一轮，被中断的会话不自动续跑）。所以：
<!-- /slot -->

<!-- slot: update-4 -->
动检出之前先按目标提交算出这次要做什么：只有需要重建投影（`ledger_rebuild`）或用户显式配置 `update.reload: "restart_host"` 的更新，才从拉取起交给终端的 `tsw host update` 一步完成，主会话不先快进检出（快进后 hooks 拒绝旧投影）；默认的 `reload_mcp` 常规更新全部在本主会话内零中断完成，不需要终端或重启 app（CP030 §2.2）。
<!-- /slot -->

<!-- slot: update-5 -->
4. **预览**（不动检出）：`whoami` 取 `runtime`，运行 `tsw host update-plan --to <目标提交> --running <runtime.commit> --json`（Copilot 下 `runtime.plugin_version` 为 null，不必传）。`terminal.recommended` 为 true 时（仅当有 `ledger_rebuild` 或显式配置 `restart_host`）不快进，按下面“在哪里做”请用户在终端运行 `tsw host update`；否则（包括默认 `reload_mcp` 与 hooks 接线变动）接着做第 5 项。预览按目标提交判断（DN030 §3.3）：改了投影版本时 `ledger_rebuild` 算作待做。`release_notes` 是这次更新带来的版本说明，可以先用一两句告诉用户。
<!-- /slot -->

<!-- slot: update-read-new -->
拉取之后，先读 `<repo>/tsw/host/update_skill.md` 与 `<repo>/tsw/hosts/copilot/slots.md` 中的 `update-*` 槽位（或在第 4 步运行 `tsw host render` 后重读数据目录的 `.github/skills/tsw-update/SKILL.md`），**按新版本的第 3 步起继续**：数据目录中的副本要到 render 后才更新，流程本身的改动因此当次生效。两者相同时照常继续。
<!-- /slot -->

<!-- slot: update-6 -->
- `state.last_update` 的 `to` 已经等于 `to`（用户已在终端运行过 `tsw host update`）：拉取与终端能做的动作都已做完，不要再做；它的 `user_steps` 是还要用户做的事（主会话 `/mcp reload`，或投影重建后的重启 app）。确认用户已经做了（`whoami` 的 `runtime.commit` 是终点提交），然后直接到第 6 步验证。
- `terminal.recommended` 为 true（要重建投影 `ledger_rebuild`，或用户显式配置按 `restart_host` 重启 Copilot app）：不在会话中逐步做第 4、5 步。先按第 5 步第 1 项报告执行中的会话会被打断哪些，再请用户在会话外的终端运行 `tsw host update`：它不会重复已做的拉取，按需要做 render、hooks 与 MCP 接线、Dashboard 重启与重建投影；结束时列出剩下的步骤（重建投影后必须完全退出并重新打开 Copilot app），最后请用户回到主会话说一句。用户回来后按上一条继续。用户不愿用终端时：计划中有 `ledger_rebuild` 的，不快进检出，暂停这次更新，告诉用户重建投影只能在终端完成；没有的，照下面第 4、5 步在会话中做。
- 其他情况（默认 `reload_mcp` 零中断更新，包括运行时代码、skill、Dashboard 与 hooks 接线变动）：在本会话中按第 4、5 步做完，不需要终端或重启 app（CP030 §2.2）。
<!-- /slot -->

<!-- slot: update-7 -->
- `ledger_rebuild`（`blocking`）：投影版本变了。新的命令行与 hooks 已拒绝旧投影，而各会话旧的 MCP 都会拒绝重建后的投影，`/mcp reload` 只能重载单个会话、无法重载运行中的 worker 与例行会话，重建之后必须重启 Copilot app：按上一节请用户在终端运行 `tsw host update`，重启后由新的 MCP 做第 6、7 步。重建之前不做其他写入。
<!-- /slot -->

<!-- slot: update-8 -->
- `reread_skills`：重读 `skills` 中你在本会话已经用过的 skill（`.github/skills/<名>/SKILL.md`），之后按新的内容工作；没用过的不用读。
<!-- /slot -->

<!-- slot: update-9 -->
- `host_rules`：Copilot app 没有 auto 模式规则，这一项不会出现；出现时按 `rules` 的说明告诉用户，不改任何 app 设置。
<!-- /slot -->

<!-- slot: update-10 -->
   - `reload_mcp`（GHCP 默认，零中断，CP030 §2）：先按第 7 步记一次生效前的记录（`verified: false`，`pending` 写 `reload`），向用户说明运行中的 worker 与例行会话**不会被打断**（新派发的 worker 会自动使用新版本），请用户在本主会话输入框输入 **`/mcp reload`** 原地重载 `tsw` MCP server，重载后在本会话发一句话（例如“已重载”），你再做第 6 步验证。若动作带 `hooks_changed: true`（或计划中含 `hooks_notice`），同时向用户写明：**hooks 配置（`~/.copilot/hooks/task-steward.json`）已更新，新建会话自动生效；`/mcp reload` 不重载已有会话的 hooks，已有运行中会话若需立即使用新 hooks 请重启会话或 Copilot app，否则可不打断**。
   - `restart_host`（用户显式配置时）：先按第 7 步记一次生效前的记录（`verified: false`，`pending` 写 `reload`），再请用户完全退出并重新打开 Copilot app，重启后在本会话发一句话（例如“已重启”），你再做第 6 步。重启会结束所有会话的 MCP 进程，各会话下一轮用新版本；被中断的 worker 不自动续跑，重启后的第一轮按 tsw-orchestrate skill 运行 `sync` 补发；例行会话的定时在重启后恢复。
<!-- /slot -->

<!-- slot: update-11 -->
     1. 配置中还没有 `control.host_project` 时先登记（hook 只对这个项目中的接班会话放行，CP008 §5）：`get_session(<你的会话 ID>)` 读出 `project_id`，核对 `path` 是数据目录、`session_type` 为 `folder`，再 `config_change`（`ops` 设 `control.host_project`，`reason` 写“登记数据目录的项目，供接班会话使用”）。然后 `create_session`：`project_id` 为它（不传 `workspace_type`），`name` 为 `tsw-main-<YYYYMMDD-HHMM>`，`kickoff.model` 取 `roles.orchestrator.model`，`kickoff.mode: "interactive"`，`kickoff.prompt`：“你是接班的 TaskSteward 主会话（自我更新，前任 <你的会话 ID>）。先 whoami 与 lease_status；前任让出租约后会发消息给你，届时 lease_acquire，再按 tsw-update skill 第 6、7 步验证并记录（起点 <from>，终点 <to>）。”；`coordinate_with_creator: false`。
     2. Copilot app 没有解除创建关系的工具：不要归档你自己（归档创建者是否连带影响新会话未经核实），由用户之后在 app 中处理旧会话。
     3. 先做第 7 步的记账（`verified: false`，`pending` 写 `reload`），再 `lease_release`，然后用 `send_session_message` 告诉新会话“租约已让出，可以 lease_acquire 并继续验证”。
<!-- /slot -->

<!-- slot: update-12 -->
   - `compact`（`instructions` 单独出现，或与 `reload_mcp` 同时出现时；注意 `/mcp reload` 不重读 `AGENTS.md`）：在完成无影响动作（与必要时的 `/mcp reload`）后，先做第 6 步的 2–4 项，再按第 7 步记一次生效前的记录（`verified: false`，`pending` 写剩余项，`notes` 写“等用户 /compact”），最后请用户在本会话输入 `/compact`、完成后发一句话（你不能自己输入斜杠命令）。用户回来后的那一轮：确认 `AGENTS.md` 的新内容已在你的上下文中，再记最终记录（`verified: true`）。
   - `clear`：Copilot app 没有清空会话上下文的工具：按 `new_session` 做（上面第 1–3 步），在 `notes` 写明。
<!-- /slot -->

<!-- slot: update-13 -->
1. `update_record`（需要用户先做一步才能生效的方式——`/mcp reload`、重启 app、`new_session`、`compact`——按第 5 步先记一次 `verified: false`，生效后再记最终结果）：`from`、`to`、`categories`、`actions`（已做的动作）、`pending`（未完成的）、`user_steps`（需要用户做的事）、`verified`（第 6 步通过时为 true）、`notes`（例如重载方式、是否包含 hooks 变动提示或被打断的会话）。用户在终端运行过 `tsw host update` 时，终端已记了一条（`state.last_update.sequence`）：`actions` 写它做过的动作（`state.last_update.actions`）加上你做的，`notes` 引用它的序号。
<!-- /slot -->

<!-- slot: update-14 -->
2. 告诉用户：更新到哪个提交、做了什么、验证结果，以及还需要用户做的事（若包含 hooks 配置变动，提醒新会话自动生效、已有会话可按需重启）；再用几行列出这次更新带来的版本说明（按新功能、改进、修复，用户的语言），没有时不写：在本会话中拉取的，用第 3 步 `update-plan` 的 `release_notes`；用户在终端运行过 `tsw host update` 的（`state.last_update`），重启或重载后 render 记录与运行时都已是终点，`update-plan` 的起点等于终点、`release_notes` 为空，这时运行 `tsw host release-notes --from <state.last_update.from> --to <state.last_update.to> --json` 取说明。
<!-- /slot -->
