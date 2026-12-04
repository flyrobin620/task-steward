# CP019 Copilot app 上的例行会话

- 状态：设计草案（T404，待用户确认）
- 实现：[DN019 例行会话](../DN019-routine.md)
- 相关：[CP013 会话适配器](CP013-session-adapter.md) · Claude Code 的对应文档 [CC019](../claude-code/CC019-routine.md)

DN019 在 Copilot app 上的做法。与 Claude 一样，例行表的执行者是一个 App 子会话，由会话内定时唤醒：`copilot-app` 声明 `timer`，定时用 `save_session_automation`（实测每 10 分钟唤醒同一会话，CP001 §3.2 第 5 项）。

## 1. 启动

1. `routine_start` 返回会话名 `routine-g<K>`、执行目录 `routine/` 与 `create_session` 的参数：`project_id` 为数据目录的文件夹项目（不传 `workspace_type`），`kickoff.mode: "autopilot"`、`kickoff.model` 为 `roles.routine.model`、映射后的权限模式（CP013），`coordinate_with_creator: false`、不设 `notify_on_idle`（CP001 §4 V3），`kickoff.prompt` 与 Claude 相同的短指令。
2. 主会话调用 `create_session`，用返回的会话 ID 调用 `routine_bind`；结果未知时按会话名对账（CP013）。没有派发窗口限制，任何一轮都能启动（CP010 §3 第 1 条）。
3. `detach=false`：Copilot 没有解除创建关系的工具，`routine_start` 返回 `detach: false`，不做 CC019 §1 第 3 步。以 `coordinate_with_creator: false` 创建，例行会话每轮结束不唤醒主会话；V3 不成立（仍收到 idle 通知）时，主会话对来自当前代次例行会话的 idle 通知不做任何事就结束这一轮（`attention` 中没有新的 reportable 事件时），费用按一次请求计（CP001 §3.3 第 2 条）。
4. 会话目录是数据目录（文件夹项目的根），不是 `routine/`：例行会话按会话 ID 识别，会话目录为数据目录本身时视为一致（DN049 §3.2）。

## 2. 每次运行

- 定时：`routine_board` 的 `arm` 动作给出 `save_session_automation` 的参数：对本会话、`every_minutes` 为 `routine.interval_minutes`、提示为“调用 routine_board，逐行执行例行项，原样转发结果；没有例行项就结束这一轮。”。App 给触发的提示加 `<session_automation>` 包裹，所以不需要 Claude 的 `<scheduled-task>` 标记（CP008 §3 的 CC-B8）。没有看到过期规则（`timer_days` 不设），`renew_after_days` 的续期照旧无害。
- 取数：与 CC019 §2 相同的例行项；WorkIQ 的工具在 Copilot 中的名字由词表给出（DN049 §3.6），`postToolUse` 的取数缓存与 CC012 §2 相同（CP012 §2.1）。WorkIQ 是否在 App 的会话中可用、名字是什么，第 3 步实测；不可用时 `teams-replies` 与 `chat-watch` 例行项不启用（配置校验给出警告，DN014 §3 的渠道降级）。
- 转发：`send_session_message` 发给 tsw 给出的持租主会话（CP013）。

## 3. 关闭与重启

- 关闭（`routine.enabled=false`）：例行会话先 `save_session_automation` 清除本会话的定时（实测 `{"clear": true}`），再由主会话 `archive_session`（文件夹项目中的会话没有 App 建的 worktree，归档不删除目录）。
- App 重启后定时恢复（实测第二次触发在重启之后到达）；忙碌中被中断的运行不续跑，下一次定时照常运行。
- 上下文清理（`context_reset_hours`）：Copilot 没有清空会话上下文的工具；到期时按 DN019 §8 换代（新建 `routine-g<K+1>`，旧代次清除定时后归档）。
