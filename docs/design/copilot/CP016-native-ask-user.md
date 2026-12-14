# CP016 Copilot app 原生交互式选择框（`ask_user`）

- 状态：已确认（T436，M-T436-1；T474 主会话非阻塞提问与门户卡片，M-T474-1、M-T474-2）
- 实现：[DN016 用户输入与主会话判断](../DN016-user-input-and-judgment.md)
- 相关：[CP008 护栏](CP008-guardrails.md) · [CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · [CP013 会话适配器](CP013-session-adapter.md) · [DN049 宿主无关的核心](../DN049-host-neutral-core.md) · 配套设计：`workdeck DN015 §7、§8.6、§21` 与 `workdeck DN010 §13` · Claude Code 对应文档：[CC016](../claude-code/CC016-question-flow-skill.md)

## 1. 目标与隔离边界

在 GitHub Copilot app（GHCP）中，主会话用普通回复列出待确认事项并结束本轮，让其他任务的消息能在用户答复前得到处理。worker 在自己的会话中继续使用原生 `ask_user` 表单（单选、多选、布尔、自由文本、多字段）。账本状态机、G-USER 来源边界、10 分钟超时转交（`handoff-scan` / Teams）与 workdeck 的 worker 表单交互不变。

**不改变 Claude Code 既有做法的硬边界**：

- Claude Code 的 `plugin/roles/worker.md` 与 `tsw/host/*_skill.md` 默认正文保持原样（如需新增槽位，仅用 `<!-- slot: … -->` 包裹原文，Claude Code 渲染结果与 golden 快照逐字节不变）。
- 核心（`tsw/guard/actions.py`、`tsw/guard/rules.py`）只按 DN049 §3.4 增加宿主无关的中性动作与通用规则，不写任何宿主名分支；`ClaudeCodeHookCodec` 永不产出新增的中性动作。
- workdeck 侧继续遵守 `workdeck` 决定 0038：Claude Code 的 `AskUserQuestion` 保持只读，下一步框与 `tsw ask_user` 的 `answer: "message"` 行为不变。

## 2. Copilot 1.0.124 实测结论

2026-12-11 在本机 GitHub Copilot app / CLI 1.0.124 隔离探针与实时会话上实测（样本覆盖 8 种表单形态与命令型 hook）：

| 实测项 | 结论 |
| --- | --- |
| 原生 `ask_user` 协议与工具形态 | Copilot 1.0.124 原生 `ask_user` 走 `elicitation.requested`（`message` + `requestedSchema`，支持 `enum`、`oneOf`、`array` 多选、`boolean`、`string` / `number` / `integer` 及多字段对象）；旧版会话存在 `user_input.requested`（`question` + `choices`）。 |
| `postToolUse` 触发与 `additionalContext` | `ask_user` 完成后会触发 `postToolUse` hook；hook 返回的 `{"additionalContext": "..."}` 会立刻附在工具结果之后进入本轮模型上下文，模型可在同一轮直接继续调用后续工具。 |
| **命令型 hook 与 SDK 回调的负载差异** | SDK 进程内回调的 `toolResult` 含 `toolTelemetry.properties.elicitation_action` 与 `sessionLog`，但 `hooks/*.json` **命令行 hook** 收到的 stdin JSON 中 `toolResult` **只包含 `resultType` 与 `textResultForLlm`**，不含 `toolTelemetry` 与 `sessionLog`。解析规则因此必须以 `resultType` 与 `textResultForLlm` 为主，若存在 `toolTelemetry` 则叠加校验。 |
| `accept` / `decline` / `cancel` 的精确输出 | - `accept`：`resultType: "success"`，`textResultForLlm` 为 `"User responded: <值>"`（单字段表单、自由输入、`oneOf` `const`、多选逗号列表、布尔 `true`/`false`）、`"User responded: k1=v1, k2=v2"`（多字段），或旧版 `"User selected: <选项>"`；<br>- `decline`：`resultType: "success"`，`textResultForLlm` 以 `"The user is not available to respond"` 开头；<br>- `cancel`：`resultType: "success"`，`textResultForLlm` 为 `"User cancelled the request."`（旧版跳过为 `"User skipped question"`）；<br>- 中断/失败：`success: false`（如 `error.code: "interrupted"`），不触发 `postToolUse`。 |
| **同步阻塞特性** | 原生 `ask_user` 阻塞当前 turn，直到用户提交/取消或该轮被中断。阻塞期间，其他会话发来的普通 `send_session_message` 与 workdeck 的普通消息会进入队列等待，直到表单关闭。 |
| `workdeck-bridge` 在 Copilot app 中可用 | 本机 Copilot app 实时会话已加载 `workdeck-bridge`（bridge v4），`ui.snapshot()` 正常返回；`ui.handlePendingElicitation` 实测支持全部 8 种形态（含自由输入、`oneOf`、多选数组、布尔、多字段、`decline`、`cancel`），均返回 `success: true`。 |

## 3. Hook 捕获与来源可信边界

### 3.1 `postToolUse` 过滤与解析

- `tsw/hosts/copilot/install.py` 的 `HOOK_FILTERS["postToolUse"]` 从 `workiq-fetch` 扩展为 `r'"toolName"\s*:\s*"(?:workiq-fetch|ask_user)"'`，其余工具调用仍在 PowerShell 层直接返回 `{}`、不启动 Python。
- `CopilotHookCodec.decode` 对 `postToolUse` 中的内置 `ask_user`（`toolName == "ask_user"`，注意 MCP 工具均带 `<server>-` 前缀如 `tsw-ask_user`，不会冲突）映射为中性 `ToolCall(kind="ask_user", ...)`，并解析结果状态 `ask_outcome`（`accept` / `decline` / `cancel` / `other`）与提取的 `ask_text`：
  1. 仅当 `toolResult.resultType == "success"`，且（若 `toolTelemetry.properties.elicitation_action` 存在，其值必须为 `"accept"`），且 `textResultForLlm` 以 `"User responded: "` 或 `"User selected: "` 开头、去掉前缀并 `strip()` 后非空时，判定为 `accept` 并取该非空文本作为 `ask_text`。
  2. `textResultForLlm` 以 `"The user is not available to respond"` 开头（或 `elicitation_action == "decline"`）判定为 `decline`。
  3. `textResultForLlm` 为 `"User cancelled the request."` / `"User skipped question"`（或 `elicitation_action == "cancel"`）判定为 `cancel`。
  4. 其余一律判定为 `other`。

### 3.2 记账与上下文注入（`Rules.on_post_tool`）

- **worker（`phase == "live"`）**：
  - `accept` 且 `ask_text` 非空：调用既有的 `_record_answer(who, ask_text)` 写入 `input.session_message`（`M-…`，`actor.via = "postToolUse"`），沿用现有投影、`collecting()` 与 `request_id` 绑定逻辑；通过 `additionalContext` 立即告知 worker 消息编号（及关联的问题编号 `Q-…`），指示其在本轮调用 `user_answer` 登记答复（或按需引用作 `requirement_change` / `follow_up_record`）。
  - `decline` / `cancel` / `other`：**不写 `input.session_message`**；通过 `additionalContext` 明确告知 worker 用户未提交答复、不得假装获得确认或自行决定，若有待答问题 `Q-…` 应在普通回复中写出问题与选项并结束本轮等待。
- **orchestrator**：新调用由 §5 在 `preToolUse` 拒绝。保留以下兼容处理，只处理升级前已经打开的表单或护栏未生效时实际返回的结果，不写 worker 的 `M-…`：
  - `accept` 且 `ask_text` 非空：通过 `additionalContext` 提示用户已通过原生选择框提交答复；后续需要填写 `user_source` 时，`channel` 填 `"main-session"`，`text` 用本次返回的实际答复内容，`message_ref` 可使用本次 `toolCallId`。
  - `decline` / `cancel` / `other`：通过 `additionalContext` 提示用户未同意或取消了选择框，不得据此登记任务、验收、配置变更或偏好，直接结束本轮。
- **routine**：在 `preToolUse` 中拒绝 `ask_user`（纳入 `CC-B11`，例行会话不得向用户弹提问框）。

### 3.3 防伪造来源护栏 `CC-B13`

Copilot app 提供 `answer_session_input` 工具，允许协调会话（主会话）代答子会话挂起的 `ask_user`。若允许主会话调用它，worker 的 `postToolUse` 会收到 `"User responded: ..."` 并误记为用户本人的 `input.session_message`，从而绕过 G-USER 来源边界（主会话代答不得充当用户批准，DN016 §5）。

因此新增护栏规则 **`CC-B13`**（见 [CP008 §3](CP008-guardrails.md)）：

- `CopilotHookCodec.tool_call` 将 `answer_session_input` 映射为中性动作 `ToolCall(kind="answer_peer_input", ...)`。
- `Rules.on_pre_tool` 对所有已识别角色（`orchestrator`、`worker`、`routine`、`revoked`）一律拒绝 `answer_peer_input`，拒绝原因写明：不得代答子会话的 `ask_user`，主会话代答或转达结果后应通过 `send_session_message`（带 `interrupt: true`）打断等待并送达结果。
- 禁用 `answer_session_input` 后，能够使 `ask_user` 以 `accept` 完成的合法来源仅剩人类用户本人（Copilot app 界面直接操作，或经 workdeck 门户认证的用户通过 `workdeck-bridge` 操作，符合 DN018 §4 与 `workdeck` 决定 0035）。

## 4. worker 与 `tsw-ask_user` 及超时转交的协同

worker 遇到任务内需要用户决定的事，按以下四步协同：

1. **先落账，再弹原生选择框**：先调用 `tsw-ask_user`（记录 `Q-…`、任务经 T11 进入 `waiting_user`、启动 10 分钟 `handoff_after` 计时器、同步 Dashboard 与 Teams 选项；只有用户本人能决定的事标 `reserved: true`）。必要时先在可见回复正文写清完整背景、选项说明与按 CP029 §2 格式化的文件双链接，然后**在同一轮紧接着调用 GHCP 原生 `ask_user`**（按场景选择单选 `enum`/`oneOf`、多选 `array`、布尔 `boolean`、文本或组合表单）。
2. **用户当场提交（Copilot app 或 workdeck）**：`postToolUse` 立即记录 `M-…` 并注入 `additionalContext`，worker 在同一轮立刻调用 `tsw-user_answer`（引用 `M-…`）登记答复并继续执行，无需额外轮次。
3. **用户点取消或跳过（`decline` / `cancel`）**：`postToolUse` 不记账并注入降级提示；worker 在普通回复中列出问题与选项后**直接结束本轮**。任务保持 `waiting_user`：用户后续直接发消息仍由 `userPromptSubmitted` 记为 `M-…`，或满 10 分钟后由 `handoff-scan` 转交主会话。
4. **10 分钟超时转交（`handoff-scan` / Teams）**：
   - worker 阻塞在原生 `ask_user` 期间，例行会话照常运行 `handoff-scan` 记 `input.handed_off` 并通知主会话。
   - 主会话在授权内 `handoff_resolve` 代答，或经 Teams / 主会话收到用户答复并 `input_resolve` 后，使用 **`send_session_message(session_id=<worker>, message=..., interrupt=True)`** 通知 worker：
     - 若 worker 仍阻塞在 `ask_user`：`interrupt: true` 会中止该轮（`ask_user` 以 `interrupted` 失败结束，不触发 `postToolUse`，不产生虚假 `M-…`），并立即以新的一轮投递主会话消息，worker 照常继续；
     - 若 worker 已经空闲：`interrupt: true` 等价于普通消息投递，无副作用；
     - 若因主会话已交接（不再是该 worker 的直接创建者）导致 `interrupt: true` 被宿主拒绝：降级为普通 `send_session_message`，并在回复/Teams 中提示用户到 worker 会话（或 workdeck）取消该提问框。
   - 若主会话已代答后用户才在 worker 的 `ask_user` 表单提交，`postToolUse` 照常记录 `M-…`，worker 调用 `tsw-user_answer` 记为 `input.late_response` 并以用户本人原话为准（DN016 §4）。

## 5. 主会话不等待表单（CC-B15）

2026-12-14 主会话复现：用户发起的对话中打开原生表单后，直到用户提交，主会话才集中收到 worker 提交、需求变更和例行会话的 `handoff-scan`、`session-scan` 通知。排队的是发给主会话的消息，不是其他会话写账本的操作。普通投递不会中断当前轮；即使用户刚发过消息，也无法预测何时会答复。

**CC-B15**：`Rules.on_pre_tool` 对 `role == "orchestrator"` 且 `ToolCall.kind == "ask_user"` 的调用一律拒绝，不区分用户轮次与后台唤醒。拒绝理由写明表单会阻塞跨会话消息处理，要求改用普通回复列出选项并结束本轮，不重试。沿用 CP008 §3 的单次与批量解析；不匹配参数里的文字或 MCP `tsw-ask_user`。worker 仍按 §4 提问，例行会话仍由 CC-B11 拒绝，CC-B13 不变。此规则阻止打开新表单，不关闭已打开的表单，也不改变宿主的消息调度。

主会话在普通回复中写清待决定的事项、短选项或编号，必要时附任务号、问题号与文件双链接，然后**结束本轮**。不轮询、不等待子会话表单。只暂停依赖该答复的操作；收到其他唤醒照常处理。用户稍后回复时核对所指事项和当前状态，有歧义时列出待澄清的事项，不猜测。未回复、其他会话的通知和超时都不是用户同意。需要 `user_source` 时引用用户实际回复的原话和消息引用，不用被拒调用的 `toolCallId`。

| 场景 | 主会话的做法 |
| --- | --- |
| `qq:` 转任务、`task-intake` 澄清、任务拆分或接手未提交改动 | 列出范围与选项；需同意的操作在明确答复后才执行。 |
| 更换评审器、模型或推理强度 | `reviewer_models` 的 `how` 与 `tsw-orchestrate` 都要求列出可选项，用户选择后才改配置。 |
| `tsw-demo` 启动、非用户主动要求的 `tsw-update` | 说明影响和选项，未确认不启动。用户直接要求更新时仍按原授权范围执行。 |
| 偏好候选、验收、`handle-input` 转达 | 按编号区分事项；保留既有来源校验、渠道与转交规则。新版本提示只告知，不自动更新。 |

## 6. 与 workdeck 的配合

在 Copilot 宿主下，`tsw-ask_user` 在 `events.jsonl` 中是普通 MCP 工具（折入步骤组），只有 GHCP 原生 `ask_user` 会渲染为提问卡片，门户中不会出现重复卡片。workdeck 侧配合补齐（见 `workdeck DN015 §7、§8.6` 与 `workdeck DN010 §13`）：

- 解析并交互式渲染全部 GHCP 表单形态（单选 `enum`/`oneOf` + 自由输入、布尔、多选数组、自由文本/数字、多字段表单）及「取消」按钮；
- bridge 升级至 v5（只增字段，向下兼容 v4 单选）；
- 从 `tool.execution_complete` 持久记录已完成提问的结果，并在实时流中同步更新，解决刷新后不回显答案的问题（`F-T348-1`），同时覆盖用户在 Copilot app 内回答的场景。

### 6.1 主会话的消息式选项卡片

主会话有短选项时，在结束本轮前调用一次 `tsw-present_question`（MCP `present_question`），然后仍按 §5 在普通回复中写出问题和选项。工具只在声明支持非阻塞提问的宿主向主会话开放。它校验 `question`（非空单行，至多 500 字符）与 `options`（1–6 项互异的单行短语，每项 1–80 字符），立即返回问题与选项，不等答复、不写账本、不创建 `Q-…` 或定时器。选项本身应能表达决定，例如「新建周报任务」「暂不新建」，涉及多个任务时写明编号。没有合适选项、工具不可用或失败时只用普通回复，不回退到原生表单。

workdeck 从该工具成功完成的事件生成轮末卡片（`answer: "message"`，`workdeck DN015 §21`）。点击只发送可见选项原文，不调用原生表单答复接口，也不代表自动批准。沿用 Claude Code 下一步卡片的有效期：会话能收消息、卡片仍在对话末尾时可以点；有后续正文时旧卡片只读，仍可在输入框写明事项答复。用户可以随时直接在 Copilot app 或门户中打字。worker 的 `tsw-ask_user` 不产生此卡片。

## 附录 A：备选方案存档（P-5）

1. **方案 B1（worker 只调用原生 `ask_user`，不调用 `tsw-ask_user`）**：未采用。原因：账本无法进入 `waiting_user`，Dashboard 看不到待答问题，10 分钟超时 `handoff-scan` 与 Teams 转交机制全部失效，也无法标注 `reserved: true` 或关联评审升级 `items`。
2. **方案 B2（超时转交后，主会话用 `answer_session_input` 把代答结果填进 worker 的 `ask_user`）**：未采用且明令禁止（`CC-B13`）。原因：`answer_session_input` 会令 worker 侧 `postToolUse` 收到与人类用户提交无法区分的 `"User responded: ..."`，导致主会话代答被误记为用户本人的 `input.session_message`，破坏 G-USER 边界。
3. **方案 B3（主会话在所有需要用户回复的场合一律调用原生 `ask_user`，含后台唤醒与验收汇报）**：未采用。原因：原生 `ask_user` 阻塞当前 turn，主会话在用户离开期间会被长时间锁死，导致并发运行的 worker 的 `submit` / `question` 与例行会话通知全部积压无法处理。
4. **方案 B4（连 worker 也禁用原生表单）**：未采用。worker 等待不占用主会话，且已有 §4 的超时转交机制。
5. **T436 原方案（只在用户实时对话时允许主会话弹框）**：§5 的复现说明，按唤醒来源区分无法限制等待时间。只修改提示也无法阻止旧指令继续要求弹框。
6. **非阻塞选择卡片**：本次在 Copilot app 1.7.0 调用 `discover_widgets` 只发现 `inbox` 和 `sessions`。前者的勾选状态可以由工具写入，不能当作用户原话；后者用于 PR / issue 会话。当前工具契约未提供能异步回传可信答复的通用表单。用普通回复的代价是主会话不再提供一键点选，用户可回复短编号。
7. **让来信打断表单**：`send_session_message(interrupt: true)` 仅供协调者中断其子会话，不能由 worker 或例行会话反向中断主会话；中断也不是挂起后恢复。`relay_session_input` 等待子会话问题解决，不是异步表单；`answer_session_input` 受 CC-B13 限制。
8. **从回复正文猜测按钮**：引用的示例或普通列表也可能变成可点选项；用专门工具明确标记，正文保留给不支持卡片的客户端。
