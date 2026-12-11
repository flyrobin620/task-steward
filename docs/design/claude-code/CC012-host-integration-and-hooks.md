# CC012 Claude Code 宿主集成与 hooks

## 1. 宿主集成 `claude-code`

`claude-code` 的插件按用户级启用，任何目录的会话（主会话、`work/<任务>/<attempt>` 或其中仓库 worktree 中的 worker、无关会话）都会加载它，所以插件只携带每个会话都需要的 MCP 注册与 hooks。主会话的流程说明不放进插件：`render_instructions` 把 `CLAUDE.md` 和 `tsw-orchestrate` skill 写进数据目录，后者是 Claude Code 的项目 skill（`<cwd>/.claude/skills/`），同时清理残留的旧 `orchestrate` skill 目录（以数据目录根为边界逐级校验无符号链接/目录联接，仅在确认 `SKILL.md` 为 tsw 生成时删除并在目录为空时删目录；无法确认归属或遇到链接时保留文件并提示用户）。Claude Code 也从上级目录加载 `CLAUDE.md` 与项目 skill（skill 的查找在 git 仓库根停下，CC006 §3），执行目录在数据目录之下的例行会话与 worker 同样会看到二者（仓库 worktree 中的 worker 只看到 `CLAUDE.md`），所以二者都写明：`whoami` 的角色不是 orchestrator 时忽略。skill 的来源在产品代码中（`tsw/host/orchestrate_skill.md`），产品更新后重新运行 `tsw host render`。同样生成的还有主会话的 `handle-input`（CC016）、`task-intake`（受理与写任务书，CC006 §4.2）、渠道 skill（CC014 §2），以及主会话与 worker 都用的 `gh-account`（CC006 §4.1）。

worker 的说明不是 skill，也不在插件里加载（Claude Code 不加载插件的 `roles/` 目录）：`render_instructions` 把 `plugin/roles/worker.md` 复制到数据目录的 `roles/worker.md`，`attempt_start` 生成的 worker 会话 prompt 以它的全文开头（DN012 §2，CC010 §2）。这样仓库 worktree 中看不到数据目录 skill 的 worker 也能拿到同一份说明；SessionStart hook 只指向提示语开头的说明与副本路径（CC012 §2）。`host render` 的输出 `written` 列出这份文件；产品更新后没有重新 render 时，副本与 `plugin/roles/worker.md` 不一致，`attempt_start` 被拒绝并提示运行 `tsw host render`；render 改变了说明时，已有 worker 会话由 hook 在下一轮提示重读副本。

插件由 Claude Code 复制到插件缓存运行，缓存里没有 `tsw` 运行时。启动器按顺序查找：`TSW_REPO` 环境变量、插件所在的产品仓库（源码树或原地使用的本地市场）、`tsw init` 写入数据目录标记文件的 `product_repo`；都找不到时 MCP server 报错退出，hooks 静默放行。

缓存副本只在插件的版本变化时才被替换（Claude Code 按 `plugin.json` 的 `version`、市场条目的 `version`、来源的提交 SHA 的顺序计算版本）。开发期 `plugin.json` 不写版本，版本取提交，产品仓库更新后 `claude plugin update task-steward@task-steward` 就会换上新副本；固定的版本字符串会让副本一直停在第一次安装时（T247 实测：app 运行的副本停在 2026-11-06 的 hooks 与启动器）。

- `tsw host render`（DN012 §2 的 `update_plugin`）在写完数据目录的文件后运行 `claude plugin update task-steward@task-steward`，幂等：副本已是最新时不变。它按 Claude Code 的安装记录（`installed_plugins.json`）比较更新前后每个 task-steward 安装与 `plugin/` 的文件，输出带 `plugin`：更新前（`before`）与更新后（`installed`）每个安装是否一致、不一致的文件、更新命令的输出，以及之后要做的事（重启会话；更新后仍不一致时先卸载再安装）。没有安装记录时不运行（安装由用户按 install-hint 做），找不到 `claude` 命令时只报告。
- 主会话的 SessionStart 比较 Claude Code 给 hooks 的 `CLAUDE_PLUGIN_ROOT` 与产品仓库的 `plugin/`，内容不一致时在注入的上下文中写明不一致的文件，并让主会话向用户说明、请用户确认运行 `tsw host render`：用户确认后由主会话运行（CC030 §2，T282；此前让用户在终端运行），之后请用户重启 Claude 会话（会话不能重启自己）；原地加载（二者是同一目录）或一致时不提示。只读。

已在运行的会话重启后才用上新副本与新的 tsw 运行时（MCP server 在会话开始时载入）。

用户的安装（终端或会话中的 `/task-steward:setup`）、把插件市场改指本机检出、写用户设置与 auto 模式规则见 [CC009](CC009-install.md)（DN009）。

规则执行：hooks 调用 `tsw guard`，按 [CC008](CC008-guardrails.md) 的 block list 拦截已知的错误动作；tsw 已把关的动作在主会话由数据目录中生成的允许规则放行，在 worker 由用户设置中的 auto 模式规则放行（执行目录不带权限规则，CC008 §6）。

## 2. hooks

| hook | 角色 | 行为 |
| --- | --- | --- |
| SessionStart | 全部 | 按会话 ID 与目录识别角色；主会话尝试领取租约（让出过租约的会话不领取，只注入只读说明，DN010 §4），并注入未读 inbox 数与 attention 摘要；worker 只注入本会话特有的信息：任务 ID、attempt、brief 路径、可写路径，并指向会话提示语开头的 worker 说明与数据目录副本 `roles/worker.md`（DN012 §2），不重复其中的规则（T276 前这里另有一份精简规则，与 `plugin/roles/worker.md` 各自漂移）；会话得到的说明版本与当前副本不同（或会话创建时还没有附上说明）时，提示完整重读副本，每个版本一次（UserPromptSubmit 同样检查）；待命会话还提示可以先读任务书、等派发后再开始，任务书更新时重读；还没有任务书时只提示等待投递；hook 输入的 `source` 为 `compact` 或 `clear` 时（上下文压缩或清空之后），worker 的提示另外要求先完整重读 `roles/worker.md` 与任务书再继续（DN012 §2，T409；`resume` 与 `startup` 不要求）；待绑定会话提示等待绑定，绑定后 `phase` 为 `standby` 时只读任务书、等派发，为 `live` 时开始 |
| PreToolUse | 已登记会话 | block list 护栏，见 [CC008 §3](CC008-guardrails.md) |
| UserPromptSubmit | worker | 检测用户消息中的 `[report]`（注入消息中出现的不算，CC018 §1；T332），注入回传协议提示；live worker 的任务不是 `accepted` / `cancelled` / `archived` 时，把用户消息原文记为 `input.session_message`（带 payload 的 `prompt_id`）并告诉 worker 消息编号：回答了待答问题时用 `user_answer` 登记，修改了任务需求时用 `requirement_change` 登记（注入的其他会话消息不记，DN016 §2、DN034 §2；T262 前只在有未获用户答复的会话内问题时记录） |
| SessionStart | routine | 注入例行会话的指令：调用 `routine_board`，逐行执行例行项并原样转发结果，不作判断，不做其他事（CC019） |
| PostToolUse | routine | `mcp__workiq__fetch` 之后把工具结果按取数参数记进 `cache/routine-fetch.json`，`routine_run` 从那里取，例行会话不转抄取到的内容（CC019 §2，T286）；其他角色不记 |
| UserPromptSubmit | orchestrator | 记下 hook 看到的每条提示是不是用户的话与它的 `prompt_id`（[CC008](CC008-guardrails.md) CC-S6），供 Stop 读不到宿主记录时使用：去掉宿主前置的 `<system-reminder>` 后还有内容，且不以注入消息的标记（CC018 §1）开头时是用户的话；一轮中途注入的消息追加在后面，不覆盖开头那条。用户的话以 `qq:` / `qq：` 开头（Dashboard「新建任务」为标记之后的原话；识别规则见 DN017，T397）时注入快速提问的提醒：在会话内回答，不登记任务、不转任务、不为它派发，需要任务时先说明理由并征得用户同意，明确的决定与每轮结束前的义务照常；不拦截工具调用 |
| Stop | orchestrator | 按开始这一轮的条目的来源判断这一轮是不是用户的 turn（CC018 §1，T343）：来源为 `human` 时是，其他来源（workdeck、其他会话、app 唤醒、定时任务等）都不是；读不到时用 UserPromptSubmit 记下的这一轮开头那条提示。运行只读 `attention`；有未处理 reportable 事件，有已超时未转交的会话内问题（提示运行 `sync`），例行会话失效（提示给它发消息重新设定），有 worker 会话的标题或归档待处置（`attention` 的 `sessions`，DN037，任何一轮），或这一轮是用户的 turn 且 `needs_prestart` 非空或例行会话需要启动（提示预启动、启动例行会话）时阻止一次结束（`stop_hook_active` 防循环），几条原因合在一条提示里 |
| Stop | worker | 记录 `worker.turn_ended` 观察事件（不改状态）；这一轮记下的用户消息（包括运行中注入的）经由 workdeck 时追加 `input.session_message_via`（CC018 §1）；若处于 `reviewing`，提示完成这一轮再结束 |

hooks 是防错护栏，不是安全边界（DN008）；skill 和 CLAUDE.md 只写流程与判断准则。
