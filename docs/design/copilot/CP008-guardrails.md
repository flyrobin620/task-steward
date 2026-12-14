# CP008 Copilot app 上的护栏

- 状态：已确认（T404）；第 3 步实现：T406（§5）；核心适配：T423（§5 第 1、3、4 条）
- 实现：[DN008 校验原则](../DN008-guardrails.md) · 宿主无关的核心改造：[DN049 §3.4](../DN049-host-neutral-core.md)
- 相关：[CP012 宿主集成与 hooks](CP012-host-integration-and-hooks.md) · Claude Code 的对应文档 [CC008](../claude-code/CC008-guardrails.md)

## 1. 目标

规则与 Claude 宿主相同：CC008 §3 的 block list（CC-B1–CC-B12）与 §4 的提醒（CC-S*）由第 2 步改写为对中性动作的规则（DN049 §3.4），Copilot 只提供解析与输出（`HookCodec`）。本文写 Copilot 的工具名、hook 输入与输出、失败方式，以及 Copilot 没有对应物的部分。规则编号沿用 CC 编号，拒绝信息与 escape 的做法相同（CC008 §3 末尾）。

## 2. 失败方式

- Copilot 的 `preToolUse` 出错时拦下工具（fail-closed，T403 H7）。DN008 §8 第 2 条要求护栏出错时放行，所以核心入口捕获一切异常并让 codec 输出“放行”（DN049 §3.4），Python 不存在或无法启动时由包装脚本 `tsw-hook.ps1` 输出放行，找不到 tsw 运行时由启动器输出放行（CP006 §1）。
- 超时：App 按 hook 定义的 `timeoutSec` 处理，超时放行（T403 H7）；tsw 的 hook 注册 20 秒。
- 规则强度：hooks 实测能拒绝（CP001 §3.2 第 3 项），但在项目信任之前启动的运行实例中项目 hooks 没有运行；用户级插件的 hooks 是否受影响待第 3 步实测（CP001 §4 V1），不成立时声明 `advisory`，G-ACCEPT 增加写入范围核对（DN006 §7）。

## 3. 解析：Copilot 的工具与 hook 输入

`preToolUse` 的输入有两种形状，codec 都要解析（CP001 §3.3 第 5 条）：

- 逐个调用：`{sessionId, cwd, timestamp, toolCallId, toolName, toolArgs, traceparent}`；
- 一批调用：`{sessionId, cwd, toolCalls: [{id, name, args}, …]}`：逐个判断，任何一个被拒就整批拒绝，拒绝信息写明是哪个调用。

工具到中性动作（DN049 §3.4）：

| Copilot 工具（`preToolUse` 中的名字） | 中性动作 | 取目标 |
| --- | --- | --- |
| `create`、`edit` | `WriteFile` | `toolArgs.path` |
| `apply_patch` | `WriteFile` | 补丁正文中每个 `*** Add File:`、`*** Update File:`、`*** Delete File:`、`*** Move to:` 后的路径（相对路径按会话目录解析） |
| `powershell`（以及运行时提供的其他 shell 工具） | `RunCommand` | `toolArgs.command`，按 PowerShell 分词（与 CC008 的 Bash / PowerShell 规则相同的分词，见 `tsw/host/shell.py`） |
| `view`、`grep`、`glob` | `ReadFile` | 路径（只用于 CC-B12：Dashboard 令牌目录） |
| `create_session` | `StartSession` | `project_id`、`name`、`workspace_type`（CC-B9 的 Copilot 版本：会话名必须是已落账、代次有效的 attempt 或例行会话代次） |
| `save_session_automation` | `ScheduleTimer` | 提示正文（CC-B8 的 Copilot 版本：见下） |
| `ask_user`（内置提问工具） | `AskUser` | `preToolUse` 对主会话所有轮次拒绝（**CC-B15**，阻塞跨会话消息，改用普通回复结束本轮，见 [CP016 §5](CP016-native-ask-user.md)），例行会话仍按 CC-B11 拒绝；worker 放行，`postToolUse` 解析 `toolResult`（CP016 §3）。不匹配 `tsw-ask_user` 或 `tsw-present_question` |
| `answer_session_input` | `AnswerPeerInput` | 所有已识别角色在 `preToolUse` 中一律拒绝（**CC-B13**，防止代答结果经子会话 `postToolUse` 伪造用户本人来源，见 [CP016 §3.3](CP016-native-ask-user.md)） |
| `create_pull_request`（内置开 PR 工具） | `CreatePullRequest` | worker、例行、已撤销与待绑定会话在 `preToolUse` 中一律拒绝（**CC-B14**，T439）：内置工具会绑定 `created_pr_number` 并把会话标题覆盖为 PR 标题（丢失任务编号前缀、破坏 DN037 标题维护），且绕过 `gh-account` 与 `delivery.create_pr` 按仓校验；worker 开 PR 改用 PowerShell 中的 `gh pr create`（受 CC-B5 校验且不改会话标题） |
| `<server>-<tool>`（MCP 工具） | `McpCall` | 服务器与工具名（tsw 自己的工具由 `mcp-gate` 把关，护栏不重复） |
| 其他 | `Other` | 放行 |

- **只看解析出的目标**：hook 能看到完整的工具参数（实测 `create_session` 的 prompt 中出现标记字符串也被探针拦下）。规则只对上表解析出的路径与命令判断，不对整段参数文本匹配，否则任务书或 prompt 中提到的命令会让建会话被误拦。
- **路径**：去掉 `\\?\` 前缀后规范化；App 建的 worktree 在数据目录之外，CC-B3–CC-B7 中“任务的 worktree”取登记的 worktree（DN049 §3.2）。
- **本会话 `files/` 写入例外（CP029 §2，T439）**：worker 的写入范围检查在 `writable_roots` 之外，额外放行**仅限当前会话自己的** `<COPILOT_HOME>/session-state/<会话 ID>/files/`（`session_id` 取自 hook 输入，模型不可伪造；逐级校验无符号链接/junction 逃逸且 `realpath` 位于 `files/` 之内），供同步面向用户查看的展示副本。同会话下的其他文件（如 `events.jsonl`、`plan.md`、`checkpoints/`）以及其他会话的 `session-state/<其他 ID>/` 一律拒绝。
- **CC-B8 的 Copilot 版本**：App 已经给定时触发的提示加 `<session_automation>` 包裹（实测），能与用户消息区分，所以不要求提示以 `<scheduled-task>` 开头；规则改为只检查 worker 不建定时（worker 的唤醒由主会话与例行会话负责）。
- **CC-B2 的 Copilot 版本**：保护的是 render 生成的 `copilot/plugin/**`、`AGENTS.md` 与 `.github/skills/**`（数据目录中），而不是 `.claude/settings*.json`。

## 4. 输出与放行

- 拒绝：`{"permissionDecision": "deny", "permissionDecisionReason": "<规则编号>：<正确做法>"}`，模型收到 `Denied by preToolUse hook: <理由>`（实测）。
- 放行：输出 `{}`（不改变 App 的权限判断）。
- 注入：`additionalContext`（CC-S* 的提醒在 `agentStop` 中给出，与 CC012 §2 相同）。
- **没有 auto 模式规则**：Claude 宿主中 tsw 已把关的动作（worker 合并、例行会话的工具）靠用户设置中的 auto 模式规则放行（CC008 §6）。Copilot 的 worker 以 `kickoff.permission_mode: "auto"` 运行（CP013），App 不再逐次批准，tsw 不写任何 App 设置；被 tsw 规则允许的动作由 App 的权限模式决定，tsw 不在 `preToolUse` 中返回 `allow` 去越过 App 的批准（不放宽 tsw 不检查的动作，与 CC008 §6 同一原则）。
- `permissionRequest` hook 不注册：它在每次需要批准时触发，tsw 不替用户批准。

## 5. 第 3 步的实现记录（T406）

实现在 `tsw/hosts/copilot/hooks.py`（`CopilotHookCodec`）。

1. **两种输入形状**：逐个调用由 `decode` 解析；一批调用（`toolCalls`）由 `local` 处理：逐个转成单个调用的输入，经核心的 hook 入口（`tsw.host.guard.run_hook`）判断，第一个被拒的调用使整批被拒，拒绝信息前加“<工具>（<调用 ID>）：”。逐个调用用核心入口已解析的数据目录与环境（`HookCodec.local` 的 `home`、`env`，DN049 §8，T423），所以命令行用 `--home` 指定别的数据目录时批量分派用的也是它（T406 时按环境再找一次，记为 F-T406-1）。
2. **shell 命令逐词检查**：`powershell` 的 `check_command` 为真（Claude 的 PowerShell 为假，CC008 §5）。App 只有 PowerShell 一种 shell，不检查就等于推送、建 PR 与合并都没有护栏；`tsw/host/shell.py` 已识别 PowerShell 的 cmdlet。worker 说明与 `gh-account` skill 的 Copilot 文字要求账号选择分两条命令（`$env:GH_TOKEN = …` 与单独的 `gh pr merge`）。
3. **工具到中性动作**：按 §3 的表；另外 `str_replace_editor`、`write` 视为写入，`rg` 视为读取，`save_session_automation` 带 `{"clear": true}` 时是 `Other`（清除不安排提示），`<server>-<tool>` 形式的名字是 MCP 调用。`create_session` 不带 `workspace_type`、名称为 `tsw-main-*` 时是主会话的接班会话（tsw-update skill）：`StartSession` 带目标项目 `project`（`project_id`），核心只在它等于 `control.host_project`（数据目录的文件夹项目，DN003 §3.5b）时按 CC-B9 的接班例外放行；没有登记时拒绝并说明怎样登记，项目不同时拒绝（T423，F-T406-8；T406 时以发起会话的目录代替目标，项目指向仓库项目的同名会话也会被放行）。其他调用的目录取 `project_id`，名称必须已落账。`apply_patch` 的补丁正文取自 `toolArgs.input`（或 `patch`、`content`），解析不出路径时为 `Other`。
4. **CC-B8**：宿主集成声明 `timer_marked`（DN049 §8，T423）：核心对主会话与例行会话的定时提示不再要求 `<scheduled-task>`，worker 设定时一律拒绝（§3）。例行会话的定时提示仍由 `routine_board` 给出（带这个标记无害）。T406 时核心对所有宿主都要求标记（F-T406-3）。
5. **消息来源**：App 注入的消息以 `<cross_session_message`、`<system_notification`、`<session_automation` 开头；codec 把开头的包装名换成核心认得的名字（`<cross-session-message`、`<task-notification`、`<scheduled-task`），正文不变，所以核心按原有规则把它们认作非用户的话。会话第一条用户消息被 App 包在 `Name this session based on the user's first message: <user_message>…</user_message>` 中，codec 交给核心的是 `<user_message>` 里的原话。
6. **CC-B2**：数据目录中 render 生成的 `AGENTS.md`、`.github/skills/**`、`copilot/plugin/**` 由 `owned_file` 保护（`integration.is_generated`）。
