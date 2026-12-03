# CC016 Claude Code 主会话的问题流程 skill

`render_instructions` 在数据目录生成项目 skill `.claude/skills/handle-input/SKILL.md`（来源 `tsw/host/handle_input_skill.md`），写明 DN016 §3 的三步（T256）：

1. **超时转交并通知主会话**：例行会话的 `handoff-scan` 转交到期的问题，转来的消息列出问题、是否 `reserved`、worker 会话，以及配置的人类渠道与各自的做法（`plugins.human_channels` 加载、`input.channels` 选中的渠道；一个也没有时写明问题留在 worker 会话）。
2. **主会话判断**：读问题与任务书，按 DN016 §5 的授权边界与因素判断。能代答时 `handoff_resolve`，再用 `send_message` 把决定告诉 worker，让它继续；`reserved` 或超出授权的交给用户。
3. **按 `plugins.human_channels` 交给用户**：配置的是什么就用什么，没有配置的方式不用。`in-session`：`input_relay`（`channel: in-session`）后在主会话中直接问，用户的答复用 `input_resolve` 登记（来源渠道 `main-session`）；`teams-chat`：`input_relay` 后按与渠道同名的 skill 发出（CC014 §2）。没有配置 `in-session` 时不在主会话里问用户（`input_relay` 也会拒绝），也不用“去 worker 会话回答”代替渠道。发送失败时问题保持待答，向用户说明，问题仍可在 worker 会话里回答。

4. **用户在主会话里的话回答了待答的问题**（T292，DN034 §1）：不论问题是否已转交，主会话用 `context_task` 读出问题正文对照用户的话；是回答就 `input_resolve`（来源渠道 `main-session`），有需求变更时再 `task_update`，把答复与新任务书一起告诉 worker；与问题无关的需求变更只 `task_update`，问题继续等待；拿不准时问用户。

渠道转回的答复与渠道的故障（Teams 的回复登记与读取失败）按渠道的 skill 处理。通用的 skill 不写渠道的工具、路径、格式与 `channel_sent` 字段：新增渠道时只加它自己的 skill，问题流程不变。

改动原因：Q-T255-1 超时转交后，主会话只在主会话里提示“去 worker 会话回答”，没有经 Teams 转达。原 skill 把“用户正在本会话对话时转达到 `main-session`”与“否则转 Teams”并列，主会话据此判断出了偏差；`input_relay` 也总是允许 `main-session`，与配置无关（用户 2026-11-10）。现在只有配置的渠道可用，本机配置为只有 `teams-chat`。
