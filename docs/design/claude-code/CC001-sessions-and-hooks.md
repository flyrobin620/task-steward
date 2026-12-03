# CC001 Claude Code 上的会话与 hooks

- 状态：设计草案（T242 r2 自 DN001 拆出；T243 增加例行会话；T251 仓库任务的会话目录为执行目录下的 worktree；T262 worker 会话中的用户消息都记录；T276 worker 会话的 prompt 以 worker 说明开头，SessionStart 只给会话特有信息；T272 主会话 Stop hook 提醒处置 worker 会话的标题与归档；T332 CC018 §1 注入消息的标记表与 workdeck 消息的识别；T334 §2.1 计划任务启动器的宿主探针，用户决定不采用；T338 CC018 §1 一轮结束时从 transcript 读出消息来源；T363 CC038 备用会话，Dashboard 新建任务写进主会话的 inbox；T380 CC038 进程停了的备用会话按 `get_session` 核对，不退役；T397 CC012 §2 主会话的 UserPromptSubmit 对 `qq:` 快速提问注入提醒）
- 日期：2026-11-08
- 实现：[DN001 总体架构](../DN001-architecture.md)
- 相关：[CC006 Claude Code 插件](CC006-plugins.md) · [CC008 Claude Code 上的护栏](CC008-guardrails.md)

## 1. 范围

本文是 DN001 在默认宿主 Claude Code（桌面 app 与命令行）上的实现：主会话如何加载指令、worker 会话如何创建与唤醒、角色解析依赖的宿主机制、hooks，以及 2026-11-05 的平台 PoC。与宿主无关的会话模型、工具面与角色规则见 DN001。

此处原有的内容已移到独立文档：[CC010 Claude Code 上的会话](CC010-sessions.md)、[CC038 Claude Code 上的备用会话](CC038-spare-sessions.md)、[CC011 Claude Code 上的角色解析](CC011-role-resolution.md)、[CC012 Claude Code 宿主集成与 hooks](CC012-host-integration-and-hooks.md)、[CC018 Claude Code 中的 workdeck 消息与插件 manifest](CC018-workdeck.md)。

## 2. 平台假设的 PoC 结果

2026-11-05 在 Claude Code 桌面 app 中实测（父会话启动探测子会话）：

| 编号 | 假设 | 结果 | 设计中的处理 |
| --- | --- | --- | --- |
| A1 | `start_session` 可用 `cwd` 打开 tsw 创建的目录（`use_worktree:false`），model / effort / permission_mode 生效 | 成立。新目录须先由用户确认信任，确认只能在用户看着主会话时弹出 | 预启动在用户 turn 中进行（CC010 §2、§3） |
| A2 | 自动 turn 中不能创建会话，提案卡片可由用户点击启动 | 成立且更严格：消息触发的 turn 完全不能创建；唤醒 turn 只能在本项目创建；提案卡片不能指定目录。任何 turn 都能给已有会话发消息 | 预启动 + 后投递；取消 worker 的提案路径（CC010 §3、DN035） |
| A3 | MCP server 在子会话中以子会话 cwd 启动 | 成立，且环境里有 app 会话 ID | 角色按会话 ID 解析（CC011） |
| A4 | 子会话能给父会话发消息，主会话忙时排队 | 成立，须用 `mcp__ccd_session_mgmt__send_message(session_id="parent")` | worker 指令固定该工具（CC010 §3）；T254 起按会话 ID 发给当前持租主会话 |
| A5 | hooks 在子会话中生效，可拿到会话 ID 与 cwd | 成立 | 防错护栏与角色识别用 hooks（CC012 §2） |
| A6 | Codex App Server 一次性线程可用 `gpt-6-astra` / `medium` / read-only | 成立（设计评审中多次使用） | 默认评审器（[CX004](../codex/CX004-reviewer.md)） |
| A7 | `archive_session` 不删除 `use_worktree:false` 会话的目录 | 成立 | 归档会话不影响执行目录与证据 |
| A8 | `get_session` 返回子会话实际 model / effort / 权限模式 | 成立；模型 ID 可能带上下文后缀（如 `[1m]`） | 比较请求值与回执时规范化（DN003 §1） |

### 2.1 没有用户 turn 时新建会话：计划任务启动器（T334 探针，2026-11-22）

T327 提出的做法（F-T327-10）：用户在自己的一轮里一次性建好只能手动运行的计划任务（app 的 `scheduled-tasks` MCP server），派发时主会话在任何一轮用 `run_scheduled_task` 新开会话，按返回的会话 ID 绑定 attempt、投递任务书，会话再移到任务目录。用户同意后在桌面 app（3p）、Claude Code 2.1.302 上实测，探针会话不绑定任务，结束后全部归档：

| 编号 | 实测 | 结果 |
| --- | --- | --- |
| L1 | 用户 turn 中 `create_scheduled_task`（不设时间，只能手动运行） | 权限模式随任务保存（auto）；返回文字写明 app 自身的操作（改计划任务、文件夹访问、设置）在没人打开该运行时一律被拒 |
| L2 | 同上，但指令来自用户让会话读的文件，prompt 要求新会话给另一会话发消息 | 被 auto 模式分类器以 “Unsanctioned Communication” 拒绝；用户在该会话中亲口批准后建成 |
| L3 | 由后台任务通知开始的一轮（非用户 turn）中 `run_scheduled_task`，没有加任何规则 | 成功，返回新会话 ID（auto 模式；同一会话前文有用户同意探针的原话，主会话中是否同样放行未验证） |
| L4 | 新会话的身份 | `run_scheduled_task` 返回的 ID 就是 hooks 与 MCP server 看到的 `CLAUDE_CODE_HOST_SESSION_ID`，`whoami` 为 `role: none`：可以按会话 ID 绑定 |
| L5 | 投递、回发、改名 | `send_message` 开始新一轮；会话按消息做写操作，能 `send_message` 回发；`set_session_title` 可改名；`list_task_runs` 列出每次运行的会话 ID |
| L6 | 并发 | 新会话首轮运行期间再次运行被拒（“already running in session …”）；首轮结束、会话空闲后即可再次运行，不需要停止或归档前一个会话 |
| L7 | 会话在哪里显示 | 只在侧栏 Routines 中该任务的 History 里，不在普通会话列表；删除计划任务时它的运行会话一并归档 |
| L8 | 会话的目录 | 固定为建任务的会话的目录。用户选一个 junction 作为文件夹建会话时，app 已把它解析成真实路径，计划任务记录的也是真实路径；改 junction 的指向不影响之后的运行 |
| L9 | 新会话 `change_directory` 到任务目录 | 被拒：“needs a person's approval, and nobody has opened this scheduled run”；用户在 app 窗口中打开该运行后，由消息开始的一轮里重试仍被拒 |
| L10 | 在 worktree 中启动的计划任务会话 | 加载该 worktree 的 `CLAUDE.md`（及其 `@AGENTS.md`）、项目 skill 与上级数据目录的 `CLAUDE.md`，与普通会话相同（模型自述） |

结论：启动器能在没有用户 turn 时新建可绑定、可投递的桌面会话，但会话只能在建启动器时的目录里工作，无法自动到达每个任务的 worktree（L8、L9），且不在普通会话列表中（L7）。可行的变通是把启动器建在数据目录的 `work/`，worker 从那里进入任务目录工作，但仓库自带的项目 skill、`.mcp.json`、hooks 与设置不会生效。**用户 2026-11-22 决定不采用启动器**（T334）：没有用户 turn 时仍按 DN018 §4 第 4 条处理（有待命会话就投递，没有就留在待启动），`claude --bg` 后台会话（F-T327-5）这次也未选。L9 只说明计划任务的运行不能移动目录；用户 turn 中 `start_session` 建的普通会话（通用待命池，F-T327-4）能否在消息开始的一轮里 `change_directory` 没有实测。证据见 T334 报告。

探针对宿主状态的改动与恢复：两个探针计划任务已删除（app 按设计把它们的 `SKILL.md` 留在用户目录的 `.claude/scheduled-tasks/` 下，需用户自己删除）；5 个探针会话已归档并读回确认；探针 worktree、本地分支与 junction 已删除，分支从未推送；用户设置没有改动（L3 不加规则即成功，原计划的临时允许规则没有用到）；账本中只有 T334 自己的会话消息与问答。
