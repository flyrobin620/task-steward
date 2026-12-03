# DN046 resume

## 1. resume 资料包

对可 resume 的任务，`task_dispatch` 生成新 attempt 的 `brief.md` 时，额外包含一个 resume 资料包（附在任务书之后，资料以数据目录内的路径给出）：

| 内容 | 来源 |
| --- | --- |
| 任务书当前 revision 全文 | `todo/Txxx.md` |
| 上一个 attempt 的 brief | `runs/Txxx/aN/brief.json` |
| 已有交付报告 | `worker_report`（如 `runs/Txxx/aN/result.html`）及其 md 来源（如有） |
| 主控验收结论与最近反馈 | `review_report`、`last_feedback` |
| PR 与产出登记 | `pull_requests`、`outputs`（含交付状态与核实时间） |
| 暂停与待答问题 | pause 字段、`input_request`、用户决定回执 |
| 执行现场 | worktree 路径、分支、base commit、候选提交 / 集成提交 |
| 依赖成果 | 已完成依赖任务的报告链接 |

worker 的第一步是**对账**，然后才继续工作：

1. 核对 worktree 是否存在，分支与提交是否与记录一致，有无未提交改动；
2. 核对 PR 当前状态（open / merged / closed）与 CI；
3. 对照报告列出“已完成 / 未完成”项。

对账发现与记录不符时，先 `progress_note` 记录差异；影响范围需要用户决定时，用 `question` 提问。

## 2. 各状态的 resume 方式

| 导入状态 | resume 方式 |
| --- | --- |
| intake | 主会话重新受理与规划（T02–T04），之后正常派发；有旧执行目录则复用 |
| paused（原暂停或 failure） | resume_condition 满足后 T21 → ready → 新 attempt 在原执行目录继续 |
| paused（import_handover） | 先核实旧 worker 已停止（旧平台会话状态或执行目录无新写入），记录证据，再 T21 |
| done（待用户验收） | 不重新执行。用户可直接验收（T22）；也可退回（T23）→ 新 revision → intake，以已有报告为基础继续 |

旧任务没有 Codex 自评审证据。为了让 resume 后的提交满足 G-SUBMIT，新 attempt 在提交前必须对自己的改动做自评审：

- 有新提交：评审范围是“导入时的 HEAD..新 HEAD”，并附导入时的报告作为背景。
- 没有新代码提交（例如只更新报告）：对更新后的报告做一轮评审。

## 3. 不支持 resume 的任务

archived、accepted、cancelled 的只读任务：

- 拒绝 `task_dispatch`、`resume`、`feedback`、`attempt_bind`；
- 可以作为 context 读取；作为新任务依赖时按 G-DEP 判定：`accepted`，以及退役前为 `done` / `accepted` 的归档任务，在被依赖的 revision 与其完成证据一致时满足依赖；`cancelled` 和取消归档的任务不满足；
- 用户要求基于它们继续工作时，主会话新建关联任务（新 ID），任务书中注明来源任务与可复用成果，不复用旧会话或 worker。
