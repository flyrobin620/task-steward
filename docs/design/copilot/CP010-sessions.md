# CP010 Copilot app 上的会话

- 状态：已确认（T404）；第 3 步实现：T406；数据目录的项目标识：T423
- 实现：[DN010 会话模型](../DN010-session-model.md) · 宿主无关的核心改造：[DN049](../DN049-host-neutral-core.md)
- 相关：[CP001](CP001-sessions-and-hooks.md) · [CP013 会话适配器](CP013-session-adapter.md) · Claude Code 的对应文档 [CC010](../claude-code/CC010-sessions.md)

## 1. 主会话

- 数据目录登记为 App 的**文件夹项目**（安装时用户在 App 中添加一次，CP006 §5），主会话是这个项目中的普通会话，用户在其中对话。它不能是某个持久 Project（persistent Project）的子会话：持久 Project 的子会话不能再建会话，被持久 Project 占用的仓库也不能被别的会话使用（CP001 §3.2 第 2 项）。
- 数据目录的项目标识：主会话第一次需要它时（建接班主会话之前，tsw-update skill）用 `get_session(<本会话 ID>)` 读出 `project_id`，核对 `path` 是数据目录、`session_type` 为 `folder`，再用 `config_change` 写入 `control.host_project`（DN003 §3.5b）。护栏只对目标项目等于它的 `create_session` 给接班例外（CP008 §5）。
- 主会话读 `tsw host render` 写进数据目录的 `AGENTS.md` 与项目 skill（CP006 §2）；二者与 Claude 的 `CLAUDE.md`、`tsw-orchestrate` skill 同源，按宿主渲染（DN049 §3.5）。
- 仓库登记：每个仓库第一次被 Copilot worker 使用之前，主会话调用 `add_repository(path=<仓库检出>)` 把检出登记为**仓库项目**（App 不弹确认，CP001 §3.2 第 2 项），再用 `config_change` 把返回的项目 ID 记为 `repositories.<id>.host_project`（DN049 §3.7）。已登记的仓库再次调用返回同一个项目（“Project ready”），可以作为核对。仓库已属于另一个持久 Project 时 `create_session` 报 “belongs to another Project”，主会话请用户在 App 中把它移出该 Project。

## 2. worker 会话的创建

`dispatch_window=false`：任何一轮（用户 turn、子会话消息、idle 通知、定时触发）都能建会话（CP001 §3.2 第 1 项），所以 Copilot 上不做预启动（`prestart=false`，DN035），也没有备用会话池（`move_into_dir=false`，DN038）：派发就是直接创建。

**仓库任务**（方案 B，DN049 §3.2）：

| `create_session` 参数 | 取值 | 说明 |
| --- | --- | --- |
| `project_id` | `repositories.<id>.host_project` | 主仓库的仓库项目 |
| `workspace_type` | `"worktree"` | App 新建 worktree，在其中启动会话 |
| `base_branch` | `attempt_start` 给出的基线：通常省略（App 用 `origin/<默认分支>`）；接手上一个 attempt 时为它的分支（CP001 §4 V2） | App 以远程默认分支为基线，本地未推送的提交不在新 worktree 中 |
| `name` | `txxx-aN-gK` | 与 Claude 相同，用于对账（DN006 §4.1） |
| `kickoff.prompt` | `attempt_start` 返回的 `prompt`，原样传入 | 与 Claude 相同（DN012 §2） |
| `kickoff.mode` | `interactive` | worker 在一轮中自主运行，结束一轮即停下等消息；问用户经 tsw 的 `ask_user`，用户在会话中直接回复（CP006 §6 第 6 条）。不用 `autopilot`：它在一轮结束、没有 `task_complete` 时自动续跑（至多 5 次，续跑提示进入 `userPromptSubmitted`），用户的答复进不来（T406 live 实测，CP001 §5） |
| `kickoff.model` | `roles.worker.model` | 取启动事件的 `launch_options.model` |
| `kickoff.reasoning_effort` | `roles.worker.effort` | 取同一事件的 `launch_options.reasoning_effort`，不沿用主会话的推理强度 |
| `coordinate_with_creator` | `true` | worker 知道创建者；回报仍发给 tsw 给出的持租主会话（CP013） |
| `notify_on_idle` | `"once"` | 第一轮结束时通知主会话，作为“已开工”的兜底信号 |

仓库任务和无仓库任务都用 `attempt.start_requested` 的 `data.launch_options` 作为 `kickoff` 的底稿，只加上返回的 `prompt`。`create` 仍只描述仓库 worktree，不用它判断是否传模型和推理强度。权限与上下文档位见 [CP013](CP013-session-adapter.md)。

创建后：

1. 从返回文本 `Created session "<name>" (id: <会话 ID>) …` 取会话 ID；返回异常或结果不明时按会话名对账（`list_sessions_and_chats` 过滤名称，DN006 §4.1）。
2. `get_session(<会话 ID>)` 读出 `path` 与 `branch`，连同会话 ID 在 `attempt_reconcile` 的回执中交给 tsw；tsw 校验后记 `attempt.worktree_adopted`（DN049 §3.2）。worker 的第一轮在回执之前就可能开始：prompt 带绑定标记，worker 先 `whoami(binding=…)`，在登记之前得到待绑定（DN049 §3.3“登记之前的身份”，与 Claude 的待绑定相同），等主会话的消息再开始。
3. 分支名：App 起 `<分支前缀>-<随机名>`，并会提示子会话用 `rename_branch` 改名（CP001 §3.2 第 2 项）。worker 说明要求改为 `<任务>-<attempt>`（如 `t404-a1`，App 保留前缀）；tsw 不把分支名当作身份，需要时从登记的 worktree 中读当前分支。
4. 仓库第一次被使用时，子会话中出现仓库信任卡片，只有用户能确认（§3 第 2 条）。主会话在派发结果中提醒用户打开新会话确认；确认前会话不开始。

**不涉及仓库的任务**（research、design 中没有仓库的）：在数据目录的文件夹项目中创建（不传 `workspace_type`），会话目录是数据目录，worker 按绝对路径在执行目录 `work/<任务>/<attempt>/` 中工作（方案 C，实测可行）。可写路径仍只有执行目录；会话目录是数据目录本身时视为一致（DN049 §3.2）。

**附加仓库**（DN039）：照旧由 tsw 在执行目录下建 worktree，worker 按绝对路径工作（方案 C）。

## 3. 平台约束

1. **建会话没有时机限制**：非用户 turn 中也能建（实测）。G-WINDOW 永远满足。
2. **仓库信任**：新仓库第一次被会话使用时要用户在子会话中确认，主会话与消息都不能代答（App 的提示原文：“Only the user can decide this…”）。每个仓库一次（CP001 §4 V5 待确认）。安装时可以先为每个常用仓库建一个探测会话完成信任（CP006 §5）。
3. **hooks 的加载**：在项目信任之前启动的运行实例没有执行项目 hooks（实测）。tsw 的 hooks 由用户级插件提供（CP006 §1），是否同样受影响见 CP001 §4 V1。
4. **App 重启**：会话恢复，但忙碌中的会话被中断且不自动续跑，待投递的 `send_session_message` 丢失（实测）。`copilot-app` 声明 `durable_delivery=false`，核心记录每次投递是否已被 worker 确认（DN049 §3.9）。主会话在重启后的第一轮（SessionStart `source: "resume"`）运行 `sync`：未确认的投递按原 `operation_id` 重投（重复投递 worker 只确认不重做，DN006 §4.1）；对 `get_session` 显示 `was_interrupted: true` 的 worker 发一条“继续”消息。
5. **会话会自行 shutdown / resume**：resume 时 MCP 进程重建（实测），tsw 的 MCP server 本来无状态。
6. **App 退出时结束所有子进程**：hooks 与 MCP 不能拉起需要长期运行的进程（CP006 §4）。
7. **worktree 在数据目录之外**（`~\.copilot\repos\copilot-worktrees\<仓库>\<随机名>`）：隔离数据目录按 `tsw-claim` 找到（DN049 §3.2）；归档会话会删除它（CP013）。
