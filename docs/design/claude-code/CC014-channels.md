# CC014 Claude Code 上的人类渠道

## 1. `in-session` 渠道

`UserPromptSubmit` hook 把用户在 worker 会话中输入的消息记为 `input.session_message`（DN016 §2；T262 前只在 worker 有待答问题时记录），worker 引用它登记答复或需求变更（DN034 §2）。这是 worker 层的会话内提问，账本中记为渠道 `in-session`；它不受 `plugins.human_channels` 控制。配置中的 `in-session` 人类渠道是另一回事：主会话在自己的会话中直接问用户（DN014 §2 的层次与命名）。哪些消息记录、哪些作为注入消息跳过，见 [CC008 §4](CC008-guardrails.md) 的 CC-S2。

## 2. `teams-chat` 渠道

DN014 §2–§3 在 Claude Code 上的做法。发送与读取都用 WorkIQ MCP（`mcp__workiq__*`，由用户连接，主会话与例行会话都能调用）；tsw 进程不能调用，所以发送与取数都由会话执行。不用 Teams MCP（`mcp__teams__*`）：T253 时它在主会话中一律返回“Session not found”，同一会话里 WorkIQ 正常；发送与读取用同一套工具，例行会话的 auto 模式规则也只需放行一个读取工具。

| 步骤 | 谁 | 工具 |
| --- | --- | --- |
| 发送问题卡片 | 主会话 | `input_relay`（`channel: teams-chat`）返回富文本卡片 `card_html`、同一内容的纯文本 `card`（不发送）与目标 chat；主会话用 `get_session` 取 worker 会话的 `link`，替换卡片中所有 `{worker_link}`；调用 `mcp__workiq__create_entity`，`parentUrl` 在目标为 `self` 时为 `/me/chats/48:notes/messages`（用户本人的自聊），否则为 `/me/chats/<chat>/messages`，`jsonBody` 为 `{"body": {"contentType": "html", "content": <card_html>}}`；再用 `channel_sent` 登记返回的消息：`chat_id` 取 `chatId`（没有时取路径中的 chat），`message_id` 取 `id`，`sender_id` 取 `from.user.id` |
| 取出答复 | 例行会话 | Teams 例行项：`mcp__workiq__fetch` 逐页先列出、再取候选消息的正文（CC019 §2），`routine_run` 运行脚本，结果转给主会话 |
| 读取全文 | 主会话 | 转来的回复标明“正文已截断”时，`mcp__workiq__fetch` 读这一条：`/me/chats/<chat>/messages/<消息 ID>?$select=id,from,body`，按全文判断，登记的原文用全文（T286） |
| 登记答复、告诉 worker | 主会话 | `input_resolve`、`send_message` |

这些做法写在渠道自己的 skill 中：`render_instructions` 生成 `.claude/skills/teams-chat/SKILL.md`（来源 `tsw/host/teams_chat_skill.md`），包括发送、回复登记（`user_source` 的字段）与读取失败的处理（主会话自己用 WorkIQ 读一次同一个 chat，区分是 chat 读不到还是例行会话的工具或权限有问题；后者让例行会话重试并告诉用户要做的事，前者告诉用户回复暂时收不回来，可以在 worker 会话里直接回答）。问题流程 skill（CC016）只指向它；例行会话转来的 Teams 回复与读取失败通知也指向它。

卡片按问题内容排版（T256）：纯文本消息（`contentType: text`）在 Teams 中不显示换行，Q-T253-1、Q-T255-1 的卡片都挤成一行。`card_html` 只用 Teams 支持的标签（`<p>`、`<br>`、`<b>`、`<ul>`/`<li>`、`<a>`、`<codeblock><code>`）：

| 部分 | 排版 |
| --- | --- |
| 标题 | `[TaskSteward] <任务 ID> <问题编号>`，加粗，单独一段；卡片的文字仍以 `[TaskSteward]` 开头 |
| 任务、问题、回复方式、worker 会话 | 各自一段，字段名加粗；worker 会话为链接 |
| 问题正文 | 空行分段，段内换行保留为 `<br>`；`-` / `*` 开头的行为列表；`1.`、`A.`、`1、` 等开头的行（选项）每行一行、保留自己的编号（回复时会说“选 A”，有序列表会重新编号）；` ``` ` 围起的代码为代码块；其余文字转义，不解释 Markdown |

消息正文是 HTML，脚本去掉标签与首尾空白后再看是否以任务 ID 开头；富文本卡片去掉标签后以 `[TaskSteward]` 开头，用户的回复照旧，读取与判断都不变。
