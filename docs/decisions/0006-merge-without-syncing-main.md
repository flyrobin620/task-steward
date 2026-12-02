# 0006 合并前不要求与 main 同步

- 状态：已接受（2026-12-02，以用户确认合并本 PR 为准）
- 取代：[0001](0001-development-process.md)“后果”中 `main` 保护规则的“分支须基于最新 `main`”一项；
  其余保护规则（必需检查 `Gate`、必须解决对话、禁止直接推送）不变
- 适用：本仓库 `main` 的 ruleset `main protection` 与合并规则

## 背景

T316 按 0001 为 `main` 启用 ruleset `main protection`，其中必需检查设为“分支须基于最新 `main`”
（`strict_required_status_checks_policy: true`），[workflow.md](../development/workflow.md) 与
[review.md](../development/review.md) 也这样要求。再加上“合并的 PR head 必须是最后一轮自评审的
HEAD”（[0003](0003-worker-delivery-loop.md)），`main` 每前进一次，所有待合并的 PR 都要同步、重跑完整
门禁、再补审一轮。T389 统计 2026-11-30 至 12-02 的 87 轮自评审，16 轮由此引起，多数没有冲突、改动
不变（F-T389-2）。

## 用户原话（2026-12-02）

- T389 会话（M-T389-2）：“R7：是不是有了R2就不用了？可以同时合并的？”（R2 即关闭 strict；worker
  答复：是，关闭后没有文本冲突的 PR 可以同时合并。）
- 主会话：“gateway好了，另外处理一下389的follow up，我已经都看过了给过意见，你按照我的意见执行，
  怎么分发task你来处理”。

## 决定

1. ruleset `main protection` 的 `strict_required_status_checks_policy` 改为 false，其余规则不变。
2. 合并前不要求分支基于最新 `main`：GitHub 报告没有冲突的 PR 直接合并，head 不变，不为同步而变基或
   补审。
3. GitHub 报告冲突时才变基；变基改变了 head，按现有规则对增量补审、重跑门禁后再合并（合并的 head
   仍须是最后一轮评审的 head）。
4. 两个 PR 各自通过、合在一起才出错的语义冲突由合并后 `main` 上的 CI 发现；完成改动的 agent 本来就要
   等合并提交的 CI（0003），失败即修复或 revert。

## 后果

- squash 后的内容可能与通过门禁的 head 不同（`main` 在其间前进了），这部分只由合并后 `main` 的 CI
  覆盖；CI 变红到修复或 revert 之间，`main` 上可能有一段红的状态。
- 只在保留“须基于最新 `main`”时才需要的 range-diff 证明（F-T389-3）不再需要。
- 规则写在 [workflow.md](../development/workflow.md)“说明”与 [review.md](../development/review.md)
  “合并”。
