# CC010 Claude Code 上的会话

## 1. 主会话

主会话是在数据目录打开的普通 Claude app 会话，加载数据目录的 `CLAUDE.md` 和项目 skill `tsw-orchestrate`（`.claude/skills/tsw-orchestrate/SKILL.md`）。两者都由宿主集成生成（`tsw host render`）。插件按用户级启用，任何目录的会话都会加载它，所以插件不携带主会话 skill。用户要求执行、继续、恢复或调整待办时，主会话按 skill 流程工作。普通仓库维护、解释问题不会开始执行真实待办。

## 2. worker 会话的创建

创建时调用 app 的 `start_session`，参数全部来自统一配置的 `roles.worker`，不继承主会话：

| start_session 参数 | 取值 | 说明 |
| --- | --- | --- |
| `initiation` | `user_asked` | 用户已要求执行该任务 |
| `context` | `fresh` | 不 fork 主会话的长上下文；任务所需背景全部在 brief 里 |
| `cwd` | `attempt_start` 返回的 `cwd`：仓库任务为执行目录下的仓库 worktree `<执行目录>/<仓库 id>`，其他任务为执行目录 | worktree 由 tsw 在 `attempt_start` 中创建（[CC006 §3](CC006-plugins.md)），不让 app 另建；执行目录不存在时 `attempt_start` 先创建（app 不接受不存在的目录，报 “folder does not exist”） |
| `use_worktree` | `false` | 在已有目录中工作；app 归档会话时不会删除该目录（CC001 §2 假设 A7） |
| `name` | `txxx-aN-gK` | K 为创建代次（DN002 §5.3），每次请求创建加 1；用于对账，在 linked 会话中唯一 |
| `model` / `effort` | `roles.worker.model` / `roles.worker.effort` | 如实记录请求值；实际值以 `get_session` 回执为准 |
| `permission_mode` | `roles.worker.permission_mode` | 不能高于主会话自身模式（平台限制） |
| `prompt` | `attempt_start` 返回的 `prompt`，原样传入：worker 说明（数据目录 `roles/worker.md`）全文，后接待命说明（预启动）或 worker 启动指令（直接启动） | tsw 生成，主会话不拼接、不改写（DN012 §2，T276）；待命说明要求先调用 whoami、可以先读任务书、等待派发；启动指令为“先调用 whoami，再按任务书 runs/Txxx/aN/brief.md 执行”；任务书正文不进 prompt；任务书 `runs/Txxx/aN/brief.md` 在预启动时已写出，待命会话可以先阅读（SessionStart 提示它不要开始工作），派发时按最新 revision 重新生成，再用 `SendMessage` 通知会话开始；需求变更后主会话同样用 `SendMessage` 通知会话重读；worker 自己登记的变更（DN034 §2）不需要通知 |
| `background` | 任务目标摘要（≥80 字） | 平台对 fresh 会话的要求 |

先写 `attempt.start_requested` 事件，再调用工具。结果未知时按会话名对账（`list_sessions {linked:true}`），不再次创建（DN002 §6 `starting` 阶段）。

新目录第一次被用作会话目录时，app 可能要求用户确认信任该目录；信任确认只能在用户正看着主会话时弹出，否则创建直接失败。预启动发生在用户本人的 turn 中，正好满足这个条件。已信任的数据目录之下的执行目录不再单独要求信任，除非该目录带有自己的设置文件：桌面 app 对带 `.claude/settings.local.json` 的文件夹会再次要求信任，即使文件中只有 `env` 与 `hooks`（2026-11-09 live 实测，确认框写明 “Execution allowed by: .claude/settings.local.json”）。因此 tsw 不在执行目录中写任何设置（[CC008](CC008-guardrails.md) §6）；需要让会话使用另一个数据目录时（如 live 运行），用会话所在的数据目录声明 `claim_sessions`（DN015 §1），不用设置文件。数据目录之外的执行目录仍须用户确认一次。仓库任务的会话目录是执行目录下的仓库 worktree，它是嵌在数据目录中的 git 仓库，数据目录的信任不覆盖它，按其主检出的信任计算：主检出已信任时不弹确认（2026-11-09 用户实测，task-steward 的 worktree），从未信任过的仓库第一次可能弹出（[CC006 §3.1](CC006-plugins.md)）。

## 3. 平台约束

以下约束经 2026-11-05 的 PoC 实测（CC001 §2）：

1. **创建会话的时机**：只有在用户本人消息所在的 turn 中，主会话才能用 `start_session` 在任意受信任目录创建会话。由其他会话的消息触发的 turn 中完全不能创建；紧跟用户 turn 的 `side-sessions-event` 唤醒 turn 中只能在本项目创建、不能指定目录。提案卡片同样不能指定目录。因此 worker 会话（必须在任务 worktree 中）只能在用户 turn 中创建。workdeck 投递的消息开始的一轮同样属于“其他会话的消息”，不能创建（T327 E6、E9；DN018 §4 第 4 条）。用计划任务在这类 turn 中新建会话的做法已实测，因不能到达任务目录而不采用（CC001 §2.1）。
2. **投递不受限**：任何 turn（包括自动唤醒与消息触发的 turn）都可以给已存在的子会话发消息，消息到达后子会话立即开始执行。
3. **唤醒**：子会话用 `mcp__ccd_session_mgmt__send_message` 给主会话发消息（`SendMessage(to="parent")` 不可用），对方忙时排队，空闲后作为新 turn 送达。`session_id` 可以是 `"parent"`，也可以是任何会话的 ID，与父子关系无关（分离后的例行会话即如此，CC019 §1）。app 不能更换已有会话的父会话，主会话交接（DN010 §4）后 `"parent"` 仍指向原主会话，所以 worker 发给 tsw 给出的当前持租主会话（工具结果的 `wake.session_id`、`whoami` 的 `orchestrator_session`），不发给 `"parent"`。只有当主会话启动的子会话**全部**不在工作、且主会话空闲时，app 才用 `side-sessions-event` 唤醒主会话，并只引用子会话最新回复的前 400 字。
4. 连续多次被自动唤醒而用户没有发消息后，后续通知会等到用户的下一个 turn（上限尚未实测）。
5. 新目录需要用户确认信任（§2）；子会话的权限模式不能高于主会话。
