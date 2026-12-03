# CX042 Codex 评审线程的归档与续用

DN042 的提交时归档与清理命令在 Codex 上的做法与实测。

| 步骤 | 请求 | 说明 |
| --- | --- | --- |
| 提交时归档 | 启动 App Server，`initialize` 后对每个线程 `thread/archive {threadId}` | 成功返回空对象；线程已归档或不存在时都返回错误 `no rollout found for thread id …`，记为 `not_found` |
| 续用已归档的线程 | `thread/unarchive {threadId}`，再 `thread/resume` | 已归档的线程直接 `thread/resume` 会失败；没有归档的线程 `thread/unarchive` 返回错误 `no archived rollout found …`，忽略 |
| 清理命令列出 | `thread/list {archived: false, sourceKinds, cursor, limit}` | 本机 App Server 拒绝非空的 `originators` 过滤，由 tsw 比较每个线程的 `originator`；评审线程的 `source` 是 `vscode`，所以 `sourceKinds` 要包含它 |
| 清理命令确认 | `thread/list {archived: true}` | 归档之后读回 |

实测（T372，codex-cli 0.163.0，Windows，已登录）：

- 用 `tsw.review.codex.run_review` 跑一轮后归档，线程出现在 `archived: true` 的列表中，不在未归档的列表中；
- 这时对它直接 `thread/resume` 失败；
- 再用 `resume_thread` 跑第二轮（先 `thread/unarchive` 再 `thread/resume`），第二轮完成，模型答出第一轮要它记住的词；
- 对已归档的线程再 `thread/archive`、对不存在的线程 `thread/archive`，返回同样的错误；对没有归档的线程 `thread/unarchive` 返回错误；
- 本机未归档线程中 originator 为 `tsw-review` 的有 231 个（`source` 都是 `vscode`），已归档的 15 个；工作目录有本数据目录的执行目录，也有 live 场景的临时数据目录。
