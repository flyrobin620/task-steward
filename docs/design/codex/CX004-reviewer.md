# CX004 Codex 评审器

- 状态：设计草案（T242 r2 自 DN004 拆出；T372 §2 第 5 步、§4、§6 评审线程的归档，待用户确认）
- 日期：2026-11-08
- 实现：[DN004 worker 自评审](../DN004-worker-self-review.md)

## 1. 范围

本文是 DN004 评审器在 Codex 上的实现：默认会话适配器 `codex-app-server` 与回退 `codex-exec`。评审包、输出契约、处置规则与轮次计数见 DN004。

## 2. 主路径：App Server 一次性线程

沿用 orchestrator-agent `agent oneshot` 已验证的方式，移植为 tsw 的 reviewer 适配器：

1. 在本机临时启动私有 `codex app-server --listen ws://127.0.0.1:<随机端口>`，结束后结束整个进程树。
2. `thread/start`：`model = roles.reviewer.model`（`gpt-6-astra`），`model_reasoning_effort = roles.reviewer.effort`（`medium`），`sandbox = read-only`，`cwd` = 执行目录，`model_context_window = roles.reviewer.context_window`，`allowProviderModelFallback = false`。
3. `turn/start` 发送评审包；等待 `turn/completed`，超时（`timeout_seconds`）则中断并记为失败。
4. 读回 finalMessage，解析 JSON。
5. 保留线程，线程 ID 记入 `rK-run.json`。同一周期的后续轮次按 `review.incremental = resume_thread` 续用同一线程做增量评审；worker 提交时 tsw 归档这个 attempt 的线程（DN004 §3.5，§6）。

模型不可用、effort 不支持或返回的模型与请求不一致时，直接判为本轮失败，**不回退到其他模型**。

## 3. 回退：`codex exec`

App Server 无法启动时，用 `codex exec` 非交互执行同一评审包（指定模型、effort、`--sandbox read-only`），输出同样按 schema 解析。回退本身记录在 `review.completed.data.transport` 中。回退也失败时记录 `review.unavailable` 交主会话判断（可稍后重试或交给人类）：**不能跳过评审，也不能改用 Claude 子代理冒充 Codex 评审**。

## 4. v1 实现细节

- `codex-app-server` 通过 stdio 与 `codex app-server` 通信（不另开端口）。线程在同一周期的各轮之间保留，下一轮按 `review.incremental = resume_thread` 续用上一轮的线程；续用前先 `thread/unarchive`（线程没有归档时它返回错误，忽略），所以清理命令先归档了的线程照样能续用。worker 提交时 tsw 归档这个 attempt 的线程（DN004 §3.5，§6）。评审器进程在 Windows 上挂起启动、放入关闭即终止成员的 Job Object 后再恢复（其他平台为独立进程组），无法放入 Job Object 时在它运行之前结束并报告评审器不可用；结束时关闭输入、等待片刻，然后无论直接子进程是否已退出都结束整个进程树，输出管道只由读取线程关闭。

## 5. 列出可用模型（T330）

DN004 §3.4 的模型列表在 Codex 上用 App Server 的 `model/list`：

1. 启动 `codex app-server`（stdio，与评审相同的进程树），`initialize` 后发 `initialized`。
2. `model/list`（参数为空对象），结果的 `data` 是模型数组，`nextCursor` 不为 `null` 时带 `cursor` 继续取。
3. 每个模型取 `id`（即 `thread/start` 的 `model`）、`displayName`、`description`、`supportedReasoningEfforts[].reasoningEffort`、`defaultReasoningEffort`、`isDefault`；`hidden` 为 true 的不列出（`includeHidden` 才会返回它们，是内部或预览模型）。
4. 关闭输入，结束进程树。

实测（T330，codex-cli 0.163.0，Windows，已登录）：一次调用返回 8 个可见模型，`nextCursor` 为 `null`；`isDefault` 为 `gpt-6.1-sol`；`gpt-6-astra` 在列表中，支持 `low` 到 `max` 五档；有的模型多一档 `ultra`，有的少 `max`，所以推理强度要按模型给出。`includeHidden: true` 另外返回 3 个 `hidden` 模型。整个过程不调用模型。

取不到列表的情形：找不到 `codex`、未登录（`model/list` 报错）、60 秒内没有结果。按 DN004 §3.4 的退路处理。

## 6. 归档与续用（T372）

DN004 §3.5 的提交时归档与清理命令在 Codex 上的做法与实测。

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
