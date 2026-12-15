# CP013 Copilot app 会话适配器

- 状态：已确认（T404）；第 3 步实现：T406（“实现记录”一节）
- 实现：[DN013 会话适配器](../DN013-session-adapters.md)
- 相关：[CP010 会话](CP010-sessions.md) · Claude Code 的对应文档 [CC013](../claude-code/CC013-session-adapter.md)

| 适配器 | 用途 | 做法 |
| --- | --- | --- |
| `copilot-app` | 主会话与 worker（interactive、delegated） | 主会话用 App 给模型的会话工具执行 tsw 落账的操作（DN006 §4）；创建参数与平台约束见 [CP010 §2–§3](CP010-sessions.md)；启动选项见下 |
| `copilot-cli` | 评审器（oneshot、direct） | 不变，见 [CP004](CP004-reviewer.md) |

**能力声明**（DN013 §1，DN049 §3.2 的新字段）：

| 字段 | `copilot-app` | 依据 |
| --- | --- | --- |
| `execution` | `delegated` | 会话工具只有模型能调用 |
| `interactive` / `user_direct_chat` | 是 / 是 | 子会话是 App 中可直接对话的会话 |
| `oneshot` / `read_only_enforced` | 否 / 否 | 评审用 direct 适配器 |
| `wake` | `push` | `send_session_message` 与 idle 通知（CP001 §3.2 第 4 项） |
| `dispatch_window` | 否 | 非用户 turn 中能建会话（第 1 项） |
| `prestart` | 否 | 不需要（CP010 §2） |
| `reuse_session` | 是 | 会话停止后可以继续发消息 |
| `open_existing_dir` | 否 | `create_session` 没有目录参数 |
| `host_worktree` | 是 | `workspace_type: "worktree"` 与 `get_session` 的 `path`、`branch`（第 2 项） |
| `close_deletes_dir` | 是 | `archive_session` 删除 worktree（第 2 项） |
| `move_into_dir` | 否 | 会话不能换目录 |
| `durable_delivery` | 否 | App 重启会丢失已接受、待送达的消息（第 6 项），tsw 记录确认并重投（DN049 §3.9） |
| `timer` / `timer_days` | 是 / 无限制 | `save_session_automation`（第 5 项）；没有看到过期规则 |
| `detach` | 否 | 没有解除创建关系的工具；例行会话不用它（CP019） |
| `rename_peer` | 否 | `rename_session` 只改当前会话自己的名称，worker 按主会话的消息给自己改名（DN037，T423） |
| `clear_context` | 否 | 没有清空会话的工具，例行会话到期换代（CP019 §3，T423） |

**启动选项**（App 1.7.0，运行时 1.0.124-3）：

- `copilot-app` 按角色的 `model` 和 `effort` 生成 `launch_options`：`{"mode":"interactive","model":"…","reasoning_effort":"…"}`。`attempt_start` 与 `routine_start` 分别把 worker 与例行会话的选项写入启动事件。主会话按事件原样传入，加上对应的 `prompt`，不自行查询配置或改档。`reasoning_effort` 是请求值，仅在模型支持时生效；宿主明确拒绝时报告原错误，结果不明先按会话名对账，不擅自换模型或降档重建。
- `mode` 控制会话何时结束一轮（CP010 §2），不控制权限。四种中性权限仍参与配置校验，但一律不传 `permission_mode`，也不改用 `autopilot`。实际批准由 App 决定（CP008 §4）。旧 `permission_names` 映射仅用于兼容例行事件的 `host_permission_mode`，不作为创建参数。
- 不新增配置项。`roles.worker.context: fresh` 是新会话的上下文来源，不是窗口大小。省略 `context_tier`：同一模型或未指定模型时按 App 契约继承创建者的档位，换模型时由运行时决定。`auto_tier` 也不传。
- 本机隔离 chat 探针（T485）：创建时带未声明的 `permission_mode: "ask"`，未报错，启动与复核均为 `AllowAll`，不能用该字段要求逐次批准。`gpt-6.1-sol` 搭配 `reasoning_effort: "low"`、`context_tier: "long_context"` 可启动；`get_session` 与 `github session status` 没有返回这两档的实际值，按 DN003 §1 记为未知。CP001 §3.2 第 2 项是旧版本的实测，不是当前接口承诺。

**interactive 动作**：

| 动作 | `copilot-app` |
| --- | --- |
| create | `create_session`（参数见 CP010 §2）；返回文本中取会话 ID |
| 登记 worktree | `get_session` 的 `path`、`branch` 交回 tsw（`attempt_reconcile`），tsw 记 `attempt.worktree_adopted`（DN049 §3.2） |
| deliver_brief / send | `send_session_message`（`session_id` 为会话 ID；“accepted” 只表示进入宿主队列，在对方下一轮边界送达；App 重启会丢，按 CP010 §3 第 4 条补发） |
| stop | App 没有给模型的停止工具，归档又会删除 worktree，所以停止与归档分开（DN002 的 T25 等迁移要求“活动 worker 已停”在前，安全归档在后）：① 主会话按落账的停止操作给 worker 发停止消息（结束当前工作、不再调用工具），tsw 同时把这个 attempt 记为停止中：之后该会话的 tsw 写工具被拒、hooks 拒绝它的写入与命令（与已撤销会话相同，CC008 CC-B10），即使它这一轮还在跑也改不了任何东西；② 主会话用 `get_session` 核实它已空闲（没有进行中的一轮），作为停止回执；③ 超过时限仍在运行时，请用户在 App 中停止该会话，再核实。停止后 worktree 保留，取消、暂停或依赖失效照常推进；归档按下面的 close 单独处理 |
| observe | `get_session`（`was_interrupted`、`awaiting_user_input`、`repository_trust`）；`get_sessions_status` 看本会话协调的全部会话 |
| find | `list_sessions_and_chats` 按名称过滤（结果很大，要自己过滤） |
| close（归档） | `archive_session`：停止会话、删除 App 建的 worktree，保留分支与提交（另写 `refs/copilot/*`，未提交的改动存成 `copilot:dirty-archive` 提交）。只在 DN049 §3.2 第 7 条的条件满足后执行：任务已验收、取消或归档，且分支已合并或已推送、没有未提交改动 |
| 改标题（DN037） | 不能跨会话直接改，由 worker 自己改：`rename_session` 只改当前会话自己的名称（“Renames only the current session, never a peer”，运行时 1.0.122+ 的工具说明，参数为 `title`；因 `create_session` 已给出初始名 `t<nnn>-a<k>-g<m>`，重复或二次改名须带 `force: true`）。主会话对 `session_check` 的 `rename` 项给 worker 会话发“[TaskSteward 改名] …”，由 worker 自己 `rename_session(title=…, force=true)`（T406 live 实测可行），worker 开工时先把自己改名为绑定消息给出的标题，没有给出时为“<任务 ID> <任务书标题>”（与 tsw 的缺省标题相同；主会话的绑定消息曾漏掉改名，会话名停在创建时的会话名，tsw 便把它当作用户改过的标题、不再改名）；`get_session` 的返回没有 `title`：`session_check` 以 `name` 作为标题、`id` 作为会话 ID，主会话把返回原样交给它（T406 live 实测；T423 起核心直接读 `name`，DN037）。适配器声明 `rename_peer: false`，`session_check` 的 `rename` 带 `by: "session"`。App 把名称截到约 40 个字符并改动英文字母的大小写（“[已验收] T005 [copilot-repo] calc.py 加 mod 并补测试”显示为“[已验收] T005 [copilot-repo] calc.py 加 mod”；短名称中第一个词之后的英文单词同样会被改成小写）；T423 起改名尽力而为（DN037）：与应有标题不同就改，改名回执记下后不再比较，所以截短、改写不会再被当成用户改过的标题，会话名停在 `t001-a1-g1` 时下一次检查照样改名（F-T406-4）。另：App 内置 `create_pull_request` 工具绑定 PR 后会把会话标题覆盖为 PR 标题（T435 / T438 实测），T439 起由 CC-B14 拒绝 worker 调用 `create_pull_request`、统一改用 `gh pr create` CLI（[CP008 §3](CP008-guardrails.md#3-解析copilot-的工具与-hook-输入)），保持会话标题中的任务 ID 前缀不被覆盖 |
| 会话地址（Dashboard 与 workdeck 中的链接） | `ghapp://sessions/<会话 ID>`（`create_session` 返回文本中给出） |
| 唤醒主会话 | push：worker 用 `send_session_message` 发给 tsw 给出的当前持租主会话（`wake.session_id`）；兜底为 `notify_on_idle` 的 idle 通知（只到创建者） |

**消息来源的识别**（DN016 §2、CC018 §1 的 Copilot 版本，`turn_origin`，DN049 §3.6）：用户在 App 中输入的消息是用户的 turn；以 `<cross_session_message>` 包裹的是其他会话的消息，`<system_notification>` 开头的是 idle 等 App 通知，`<session_automation>` 包裹的是定时触发，都不是用户的话。hook 只记录用户的 turn 中的消息（CP012 §2）。

## 实现记录（T406）

- 能力声明见 `tsw/hosts/copilot/__init__.py` 的 `COPILOT_APP`。主会话 skill 的槽位 `orchestrate-11`、`orchestrate-13` 分别负责 worker 与例行会话的创建。
- `check_worktree`：回执的 `worktree.path` 必须是 `get_session` 返回的路径（不带 `\\?\` 前缀）；其余校验由核心做（DN049 §3.2 第 3 条）。`session_href` 为 `ghapp://sessions/<会话 ID>`。
- stop 的三步、observe、find 的做法写在主会话的 skill 中（Copilot 的槽位文字），tsw 一侧没有额外的代码。
