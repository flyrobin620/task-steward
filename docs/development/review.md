# 评审、PR 与合并

开 PR、评审 PR 或回复评审意见时，读本文。

## 评审

- PR 一开就启动独立评审，与 CI 并行；串行会让等待时间翻倍。
- 评审者使用与作者不同的模型：同一模型有相同的盲点。评审器与 TaskSteward 的 worker 自评审相同
  （[DN004 §3](../design/DN004-worker-self-review.md)）：由 tsw 启动、只读，结果由 tsw 读回并记账；
  编排器派发的任务用 `review_run`（`tsw review run`）。默认是 `codex-app-server`（Codex `gpt-6-astra`，
  推理强度 medium，只读沙箱）。作者本身是 Codex 时，把 `roles.reviewer.session` 改为 `claude-headless`
  （`claude -p`，[CC004](../design/claude-code/CC004-reviewer.md)）或 `copilot-cli`（`copilot -p`，
  [CP004](../design/copilot/CP004-reviewer.md)），同时把 `roles.reviewer.model` 改为该评审器支持、与作者
  不同的模型（默认的 `gpt-6-astra` 不能用于这两种评审器，模型约定见对应文档 §4）。不在 tsw 任务中的
  作者，按对应文档 §3 的调用约定直接运行同样的只读命令。
- 评审请求写明意图、必须保持的不变量、刻意的取舍，以及评审的提交 SHA，避免取舍被当作问题反复提出。
- 评审意见是假设。核对：
  - 能否经受支持的入口触发，包括它需要的并发、失败或恢复序列；
  - 对用户或运行的影响，以及证据。区分实际发生的事故、复现的失败和静态推理；人为构造的测试不能
    证明生产影响，没有发生过事故也不能否定可达的缺陷；
  - 最小的充分修复，权衡复杂度、I/O 与维护成本。
- 修复确认的问题，或写明约束与理由后拒绝。每条意见都要回复；只有处理完的意见才能标记为已解决。
- 评审以 head 提交为准，对较早推送的评审不算数。修复后对最终 head 做增量评审，直到没有未处理的
  意见。
- 意见陆续到达时陆续处理；修完所有已知问题，重跑本地门禁，然后一次推送。

## PR 模板

模板在 [`.github/pull_request_template.md`](../../.github/pull_request_template.md)：意图（含 use case
与迁移编号）、设计、版本说明、验证表（层级 / 是否运行 / 结果，注明真实或模拟）、未验证项、安全与身份影响、
兼容性、发布与回滚。

## 版本说明

用户能看到或能做的改动（主会话与 worker 的行为、Dashboard、命令行、安装与更新）在同一个 PR 中向
`tsw/release_notes.json` 末尾加一条说明（格式与措辞见 [DN030 §3.1](../design/DN030-self-update.md)）：
编号接上一条，日期写合并的日期，`kind` 为 `feature`、`change` 或 `fix`，中英文各一句，从用户的角度写，
不写任务号、PR 编号、内部名称或文件路径。内部改动（重构、测试、文档、CI、开发工具）不写。该写而没有写
是一条评审意见；格式由单元测试检查。两个 PR 取了同一个编号时，后合并的那个按 GitHub 报告的冲突变基并改号。

## 合并

- `main` 受保护：禁止直接推送与强推，必需检查 `Gate`（来自 GitHub Actions），必须解决所有对话。由仓库
  ruleset `main protection` 实现，2026-11-20 起生效（T316）。必需检查不要求分支基于最新 `main`
  （`strict_required_status_checks_policy` 为 false，2026-12-02 起，T390，
  [0006](../decisions/0006-merge-without-syncing-main.md)）：没有冲突的 PR 直接合并，head 不变、不补审；
  GitHub 报告冲突时才变基，变基后对增量补审、重跑门禁；合并后 `main` 上的 CI 失败即修复或 revert。
- 合并方式为 squash；PR 标题用英文，格式 `<area>: <summary>`。
- 完成改动的 agent 在以下条件全部满足时合并：`Gate` 在最终 head 上为绿；最终 head 的评审通过；所有
  意见已回复并解决。由编排器派发的任务由 worker 自己合并（不论任务类型），合并后等 `main` 上合并提交的
  CI 通过、跑完需要在合并后运行的 live 场景，再提交；编排者只核对 worker 附的证据
  （[0003](../decisions/0003-worker-delivery-loop.md)）。
- 需要用户明确确认才能合并的改动范围（规则文档、决定记录与设计文档）见 AGENTS.md 第 4 节。确认须来自
  用户本人（PR 评论、批准或对话中的明确答复；worker 在自己的会话中直接问用户），并在 PR 中记录来源与
  范围；编排者或 worker 的判断不能代替。一个任务确认一次即可：确认后评审或 PR 意见引起的修改不再重新
  确认，新增或删除护栏规则、改变已确认的决定除外。
- 仓库所有者（admin 角色）可以绕过保护规则，仅用于紧急修复，并在 PR 中写明原因。agent 使用的也是
  所有者账号，合并时不绕过（不用 `gh pr merge --admin` 或直接推送 `main`）。
