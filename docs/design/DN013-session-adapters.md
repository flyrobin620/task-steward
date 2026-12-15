# DN013 会话适配器（P2）

## 1. 职责与能力

会话适配器负责某个宿主里会话的创建、续用、停止和观察。同一个适配器可以承载两种用途：

- **interactive**：长期存在、可续用、用户可能直接对话的会话，用于 worker（以及主会话所在的宿主）。
- **oneshot**：一次性、可被 tsw 同步调用并拿回结果的会话，用于评审。

```python
@dataclass(frozen=True)
class SessionCaps:
    execution: Literal["direct", "delegated"]
    interactive: bool               # 能否承载 worker（需同时满足 DN006 §4.1 的关联标记）
    oneshot: bool                   # 能否完成一次性调用并返回最终消息
    read_only_enforced: bool        # 能否由宿主强制只读（评审器必需）
    incremental: bool               # oneshot 能否续用同一线程做增量评审
    oneshot_archive: bool           # oneshot 的线程能否由 tsw 归档（worker 提交时归档，DN042）
    user_direct_chat: bool          # 用户能否在会话里直接对话
    wake: Literal["push", "poll", "none"]
    dispatch_window: bool           # 是否存在“当前 turn 不能启动会话”的限制（G-WINDOW）
    prestart: bool                  # 能否先创建会话、之后再投递任务书（两阶段启动）
    reuse_session: bool             # 停止后能否续用同一会话
    open_existing_dir: bool         # 能否在已有目录（tsw 创建的 worktree）启动会话
    host_worktree: bool             # 宿主为会话新建 worktree 并能读回路径与分支，tsw 登记（DN049 §3.2）
    close_deletes_dir: bool         # 归档或关闭会话时宿主删除它的 worktree（DN049 §3.2）
    move_into_dir: bool             # 会话能自己移到另一个目录（备用会话池的前提，DN038）
    durable_delivery: bool          # 宿主接受的消息一定送达（重启不丢）；为 false 时 tsw 记录确认并重投（DN049 §3.9）
    timer: bool                     # 能否在会话内定时唤醒（例行会话，DN019）
    detach: bool                    # 宿主在被启动会话每轮结束时通知启动者，且能解除这层关系（DN019 §8）
```

## 2. 接口

```python
class SessionAdapter(Protocol):
    def capabilities(self) -> SessionCaps: ...
    # interactive
    def create(self, req: StartRequest) -> Result[SessionRef] | Operation: ...        # 阶段 1：创建（带 generation 与关联标记）
    def deliver_brief(self, ref: SessionRef, brief: str, *, op_id: str) -> Result[None] | Operation: ...  # 阶段 2
    def send(self, ref: SessionRef, message: str, *, op_id: str) -> Result[None] | Operation: ...
    def stop(self, ref: SessionRef) -> Result[None] | Operation: ...
    def observe(self, ref: SessionRef) -> Result[SessionFact] | Operation: ...      # live / stopped / missing / archived
    def find(self, name: str) -> Result[SessionRef | None] | Operation: ...         # 结果未知时按会话名对账
    def close(self, ref: SessionRef, *, keep_dir: bool = True) -> Result[None] | Operation: ...
    def map_permission(self, mode: NeutralPermission) -> str: ...                   # 中性权限 → 宿主名称
    # oneshot（只要求 direct 实现）
    def run_oneshot(self, req: OneshotRequest) -> Result[OneshotResult]: ...        # 返回最终消息与线程引用
    def resume_oneshot(self, thread: str, req: OneshotRequest) -> Result[OneshotResult]: ...
    def close_oneshot(self, thread: str) -> Result[None]: ...                       # 归档线程（oneshot_archive 为真时，DN042）
```

`StartRequest` 只含中性字段：`name`（`txxx-aN-gK`）、`cwd`、额外可写根、`model`、`effort`、`permission`（中性：`ask` / `edits` / `auto` / `full`，与 DN003 `roles.*.permission_mode` 同一套取值）、`prompt`、`background`。`map_permission` 把中性值映射为宿主名称（Claude Code 见 CC013）。

`OneshotRequest` 含 `cwd`、`model`、`effort`、`read_only=true`、提示正文、超时；只读由适配器用宿主机制强制，不用中性权限取值。

## 3. 实现

| 实现 | 方式 | interactive | oneshot（只读方式） | 增量续用 | 用户直接对话 | dispatch_window |
| --- | --- | --- | --- | --- | --- | --- |
| `claude-app` | delegated | 是（做法见 [CC013](claude-code/CC013-session-adapter.md)）；支持预启动 | 否（只能由模型调用，tsw 无法同步等结果） | — | 是（侧栏子会话） | 是 |
| `claude-headless` | direct | 待验证（Agent SDK 会话） | 是：`claude -p`，只开放 `Read`、`Grep`、`Glob`，`dontAsk`，不加载插件、hooks 与 MCP（[CC004](claude-code/CC004-reviewer.md)，T331 实测） | 是（`--resume`） | 否 | 否 |
| `codex-app-server` | direct | 原型（T369）：tsw 经 `thread/start` 在任意目录建线程、按线程注册 tsw MCP，第一轮后按名称找回（[CX013 §1.2](codex/CX013-session-adapters.md)）；尚未接入派发 | 是：一次性线程，`sandbox=read-only` | 是（resume thread；worker 提交时归档，DN042） | 是（Codex 桌面 app 或 `codex resume`） | 否 |
| `codex-app` | delegated | 待实现：桌面 app 给模型的 `create_thread` / `send_message_to_thread`，只能在已登记的项目中建线程，每次调用默认要用户批准（[CX013 §1.1](codex/CX013-session-adapters.md)） | 否 | — | 是 | 待验证 |
| `codex-exec` | direct | 否 | 是：`codex exec`，`--sandbox read-only` | 否（每轮全量 + 上轮意见） | 否 | 否 |
| `copilot-app` | delegated | 是：`create_session` 在 App 建的 worktree 中启动，tsw 按 `get_session` 的路径登记（`host_worktree`）；`send_session_message`；按会话名对账（做法见 [CP013](copilot/CP013-session-adapter.md)，T404 阶段 0 实测） | 否 | — | 是（app 独立会话） | 否（T404 实测：非用户 turn 中能建会话） |
| `copilot-cli` | direct | 否 | 是：`copilot -p`，只开放 `view`、`grep`、`glob` 并拒绝写入与命令（[CP004](copilot/CP004-reviewer.md)，B2 已实测） | 是（`--resume`） | 否 | 否 |
| `remote-hub` | direct | 是：`POST /api/sessions`（intentId 关联） | 否 | — | 是（Portal 会话页） | 否 |

interactive 动作（`create`、`deliver_brief`、`send`、`stop`、`observe`、`find` 与唤醒主会话）在各宿主上的做法见实现文档：`claude-app` 见 [CC013](claude-code/CC013-session-adapter.md)，`copilot-app` 见 [CP013](copilot/CP013-session-adapter.md)，`codex-app-server` 与 `codex-app` 见 [CX013 §1](codex/CX013-session-adapters.md)。尚无实现文档的宿主（`remote-hub`）的映射暂列于此，建立实现文档时移出：

| 动作 | `remote-hub` |
| --- | --- |
| create | 创建 native session（intentId） |
| deliver_brief | 会话消息 API |
| send | 会话消息 API |
| stop | 会话中断 |
| observe | 会话状态 / 事件 |
| find | 按 intentId 读取 |
| 唤醒主会话 | push：会话停止事件 |

## 4. 三个角色各自选用会话适配器

主会话、worker、评审器分别在配置中指定会话适配器，三者可以不同：

| 角色 | 配置 | 要求的能力 |
| --- | --- | --- |
| 主会话 | `roles.orchestrator.session` | 主会话所在宿主；用户在该宿主中打开主会话 |
| worker | `roles.worker.session` | `interactive`；若 `execution=delegated`，必须与主会话是同一宿主（委托操作只能由同宿主的主会话执行） |
| 评审器 | `roles.reviewer.session`（可选 `fallback_session`） | `oneshot`、`direct`、`read_only_enforced`；`incremental` 可选，没有时每轮全量评审并附上轮意见 |

评审为什么必须 `direct`：worker 经 `review_run` 异步启动、`review_status` 续查（DN004 §3.4），但 tsw 必须直接调用评审器并自行读回结构化意见。delegated 实现只能由模型执行，要由某个模型把结果交回 tsw。交回的结果不能证明出自评审器：由 worker 的模型启动宿主子代理、再交回结果的方式（T325 的 `claude-subagent`）因此在 T331 删除（DN004 §3，CC004 附录 A）。`claude-app`、`copilot-app` 不能做评审器，同一宿主的 direct 形态（`claude-headless`）可以。

评审协议（评审包渲染、输出 schema 校验、轮次与周期计数、增量范围）属于核心，与选用哪个会话适配器无关（DN004）。配置校验在评审器与 worker 使用同一模型时给出警告（不阻止），提醒评审视角的独立性下降。

**为什么 Codex 原生子代理（`spawn_agent`）不作为默认实现**：它只受创建它的主会话控制，用户不能直接对话，也不能交接。只有在主会话就是 Codex 线程、并且用户接受这些限制时才启用 `codex-native`，能力声明中 `user_direct_chat=false`、`reuse_session` 仅限同一主会话。

## 5. 宿主没有父子会话时的分组（T369）

谁是哪个任务的 worker、谁是主会话，只由账本决定（`attempts.session_ref` 与调度租约的持有者），不依赖宿主的父子关系：宿主中的分组、Dashboard 与 workdeck 门户中的树都是账本的投影。主会话交接后 worker 仍挂在原主会话下（DN010 §4）已经说明宿主关系不可靠；Codex 的线程彼此平级，Copilot CLI 的会话也没有父会话。

- 宿主有可编程的分组时（Codex 的线程分组与置顶），宿主集成为每个数据目录建一个分组，把 worker 会话放进去，主会话置顶；标题按 DN037，基准中含任务 ID。
- 门户需要树时，向 tsw 的标签接口（DN018 §2）取每个会话的逻辑父会话：worker 的父会话为当前持租主会话；没有持租者时为最近一次让出租约的主会话，从未有人持租时为启动它的主会话。tsw 登记过的会话以这个关系为准，宿主自己的父子关系只用于 tsw 没有登记的会话。
- 宿主各自的做法见实现文档（Codex：[CX018](codex/CX018-workdeck-aggregation.md)）。
