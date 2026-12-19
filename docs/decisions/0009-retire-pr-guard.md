# 0009 退役 CC-B14，worker 在 PR 标题中保留任务 ID

- 状态：已接受（2026-12-19，用户在 T509 会话中确认，Q-T509-1、M-T509-2）
- 仅取代 [0008](0008-guardrails-own-data-and-tools-only.md) 第 2 条中保留 CC-B14 的部分。

## 背景

Copilot app 关联 PR 后可能用 PR 标题覆盖会话标题。强制使用 `gh pr create` 既不能避免关联，又与宿主默认开 PR 的方式冲突。显示标题变化不改变 tsw 的任务绑定、状态机或用户消息来源。

## 决定

退役 CC-B14，不再拦截内置开 PR 工具。worker 在每个获准创建的 PR 标题前部保留任务 ID，标题格式与工具选择见 [DN002 §3.6](../design/DN002-task-state-machine.md) 和 [CP012 §1](../design/copilot/CP012-host-integration-and-hooks.md)。

## 后果

宿主仍决定是否允许开 PR；任务书授权、账号核对、评审、合并与提交核验不变。标题约定方便追溯，不保证会话名不变。旧插件仍可传入 `create_pr`，核心不再据此查身份或拒绝调用（[DN049 §10](../design/DN049-host-neutral-core.md)）。编号不复用。
