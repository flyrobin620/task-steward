# DN004 worker 自评审：评审与迭代决策

- 状态：设计草案（T233 r5，已按 PoC 结果修订；T325 修订评审器实现与可关闭的自评审；T331 Claude 评审器改为由 tsw 启动的 `claude-headless`，删除子代理方式；T330 DN041 评审模型的列表与选择；T372 DN042 评审线程的归档，待用户确认；T379 DN042 `--archive` 只由用户在终端运行；T387 DN039 §2 多仓库任务的评审覆盖附加仓库，用户 2026-12-02 确认）
- 日期：2026-11-05
- T481（2026-12-15，用户确认）：异步自评审与仓库独立评审的关系（§2.1、§3.4、§3.5，[决定 0007](../decisions/0007-async-review.md)）。
- 相关：[DN002 任务状态机 §3.3](DN002-task-state-machine.md) · [DN003 统一配置](DN003-unified-config.md) · 实现：[CX004 Codex 评审器](codex/CX004-reviewer.md) · [CC004 Claude Code 评审器](claude-code/CC004-reviewer.md) · [CP004 Copilot CLI 评审器](copilot/CP004-reviewer.md)

## 1. 目标与变化

worker 完成任务成果后，**由 worker 自己**启动配置的只读评审器（默认 Codex `gpt-6-astra`，推理强度 `medium`，只读沙箱）评审，逐条处置意见，并自行决定迭代还是定稿。定稿后提交给主会话验收，最后交用户人工验收。

与 orchestrator-agent 相比：

| 项 | orchestrator-agent | 本设计 |
| --- | --- | --- |
| Astra 对照版（另一模型独立出一版成品再比较） | 默认用于面向用户的图、报告正文和 HTML | **删除** |
| 代码审查 reviewer | worker 或主控按需启动 | 默认所有任务类型**必经**的自评审环节；只有用户能全局、按仓库或按任务关闭（§9） |
| 是否迭代 | 主控根据审查反馈决定 | worker 决定；主控在验收时复核其处置理由 |
| 证据 | 审查意见写在报告里 | 每轮请求、结构化结果、逐条处置分别落盘并进入账本 |

## 2. 流程

![自评审循环](diagrams/review-loop.svg)

图源：[diagrams/review-loop.mmd](diagrams/review-loop.mmd)

1. **成果就绪**：代码 / 设计任务已在 worktree 提交；研究任务的报告草稿已写入 `work/Txxx/aN/`。
2. **生成评审包**：worker 调用 `review_run`，tsw 按任务类型渲染 `review/rK-request.md`，内容包括：
   - 任务书当前 revision 的目标与验收要求（原文）；
   - 评审范围：代码 / 设计为 `base..HEAD` 的 diff 和变更文件列表（任务登记了附加仓库时每个仓库各自一段，DN039 §2），研究为报告与证据目录；
   - 已执行的验证命令及其结果摘要；
   - 适用的目标仓库约定文件路径（reviewer 自行只读查阅）；
   - 输出 schema 与严重级别定义；
   - 增量轮次另含上轮意见、worker 的处置，以及上轮 HEAD..新 HEAD 的 diff；
   - 评审器不能运行命令时（§3.1），本轮范围的完整 diff 写入 `review/rK-diff.patch`，请求中给出路径。
3. **调用评审器**（§3）：tsw 启动一次性只读评审进程或线程。MCP 立即返回受理回执，worker 用 `review_status` 续查；等待评审器、读回最终消息的是 tsw 后台进程。
4. **结构化结果**：解析为 `review/rK.json`；不满足 schema 时视为该轮失败（E02 重试）。
5. **逐条处置**（`review_triage`）：阻断项（`review.block_on` 中的级别）只能标为 `fix` 或 `reject`；非阻断项还可以标为 `defer`。`reject` 和 `defer` 必须写理由。阻断项确需延后时，worker 不能自行 defer，而是提交 `review.defer_requested` 交主会话判断。
6. **决定**（`review_decide`）：
   - `iterate`：存在需修复的阻断项，且本周期轮次 < 本周期有效预算（`max_rounds` + 主会话追加 + 用户追加，见 DN002 §3.3）。修改并提交新 HEAD 后进入下一轮增量评审。
   - `finalize`：每个阻断项都已按 G-SUBMIT 处置：`fix` 且已验证、有据 `reject`、主会话认定不成立（`review.finding_overruled`），或经主会话 / 用户批准延后（`review.defer_approved`，列入报告“已知问题”）。
   - `escalate`：本提交周期预算用完仍有阻断项（`review.budget_exhausted`）、阻断项需要延后（`review.defer_requested`），或评审器不可用（`review.unavailable`）。worker 随即在自己的会话中问用户（`ask_user`，DN016 §2），由用户决定追加轮次、认定意见不成立、批准延后或调整方向；任务进入 `waiting_user`。超时无回复时转交主会话，主会话可在授权边界内代为决定（DN016 §3）。
7. **终版一致性**：`finalize` 时如果当前 HEAD 晚于最后评审的 HEAD（例如定稿后改了报告链接），必须对差异再做一轮增量评审；这一轮同样计入本周期预算，预算耗尽时 `escalate`。
8. **提交**：调用 `submit`，tsw 执行 G-SUBMIT（DN002 §4）。

### 2.1 开发任务只替换评审工具链，不改变评审内容

`plugin/roles/worker.md` 的“自评审”段落对所有宿主通用，由 `tsw host render` 分发，不能只在某个宿主或某个目标仓库里加规则。给 worker 的指令是：

> **仓库已有代码评审步骤时，主动用 `review_run` 替代原评审工具链，只换工具，不改评审内容。** 自评审开启时，先读主仓库和各附加仓库的评审指令及其引用的清单、模板。按仓库把原有评审范围、检查项、判定标准和所需证据完整带入本轮请求（通过 `notes` 写明要求和可读的来源路径，附验证结果与取舍）。即使仓库要求开 PR 时调用内置 review 工具、脚本或 `code-review` 子代理，也只用 tsw 评审同一最终 HEAD，不再启动原工具或另起评审会话，不修改目标仓库的评审文件。逐项核对评审结果，缺项不能算通过。

例如，仓库要求“开 PR 后运行评审脚本，检查兼容性与回滚方案”，worker 把兼容性与回滚方案两项及原判定标准交给 `review_run`，在 PR 中引用覆盖最终 HEAD 的评审与处置，不再运行脚本中的重复代码评审。脚本还负责执行静态检查时，仍单独执行静态检查。无法分离或无法取得原评审要求时，说明冲突并上交，不擅自删项或再跑一套评审。

要求跨模型时核对实际评审模型与作者不同。HEAD 变化仍须补审；漏审仓库、模型不符合要求或评审不可用时先解决或上交，不把未满足的条件报告为通过。

只替代重复的通用代码评审，不修改目标仓库的规则。不替代指定人或团队的批准、分支保护、CI、专项安全检查或静态分析；实际收到的评论仍逐条核实、回复与解决。自评审关闭时没有可替代的证据，按 §9 执行。

## 3. 评审器调用

评审器不是单独的插件类型，而是按任务指定的 `reviewer` 与全局默认 `roles.reviewer`（DN003 §3.1）选用一个能做评审的会话适配器（`oneshot`、`direct`、`read_only_enforced`，DN013 §4），可以与主会话、worker 使用的适配器不同。评审包渲染、输出 schema 校验、轮次计数与增量范围属于 tsw 核心。

**评审器由 tsw 启动，结果由 tsw 读回并记账，不经过 worker**。异步的是 worker 与 tsw 之间的请求；tsw 对评审器的调用仍是同步、直接的。用户（T331，2026-11-21）：“评审器由 tsw 自己启动并读回结果，然后记账，结果不经过 worker 的手。>> 核心点在这里。reviewer是由tsw启动的。”因此不提供由 worker 启动评审器、再把结果交回的方式（T325 的 `claude-subagent` 已删除，附录 A）。worker 仍能影响评审的输入（范围起点、`notes`、代码中的注释），评审器从请求与它自己读到的文件判断。

### 3.1 评审器实现

| 会话适配器 | 方式 | 只读的强制方式 | 增量轮次 | 实现文档 |
| --- | --- | --- | --- | --- |
| `codex-app-server`（默认） | 同步：Codex App Server 一次性线程 | `sandbox=read-only` | 续用线程，只审增量 | [CX004 §2](codex/CX004-reviewer.md) |
| `codex-exec`（回退，尚未实现） | 同步：`codex exec` | `--sandbox read-only` | 每轮全量并附上轮意见 | [CX004 §3](codex/CX004-reviewer.md) |
| `claude-headless` | 同步：`claude -p` 非交互 | 只开放 `Read`、`Grep`、`Glob`，`dontAsk`，不加载插件、hooks 与 MCP | 续用会话（`--resume`），只审增量 | [CC004](claude-code/CC004-reviewer.md) |
| `copilot-cli` | 同步：`copilot -p` 非交互 | 只开放 `view`、`grep`、`glob`，拒绝 `write`、`shell`、`memory`、`url` | 续用会话（`--resume`），只审增量 | [CP004](copilot/CP004-reviewer.md) |

所有实现共同的规则：

- 使用配置指定的模型与 effort。模型不可用、effort 不支持，或评审器实际使用的模型与请求不一致（包括宿主或管理策略换了模型）时判为本轮失败，**不回退到其他模型**。
- 默认评审器与回退都失败时记录 `review.unavailable` 交主会话判断（可稍后重试或交给人类），**不能跳过评审**（自评审关闭的情形见 §9），**也不能改用配置以外的评审器**：worker 自己启动的子代理不是评审器，它的结论不能代替一轮评审。
- 不能运行命令的评审器（`claude-headless`、`copilot-cli`）由 tsw 把本轮范围的完整 diff 写入 `review/rK-diff.patch`（续用线程的增量轮次只写增量；不续用时在后续轮次另有上一轮 HEAD 以来的 `rK-diff-since.patch`），请求中给出路径。评审器只读查阅执行目录、报告草稿与评审包，不运行测试；测试与验证结果以 worker 在 `notes` 中写明的为准，评审器把无法核实的事项列入 `unverified`。

### 3.2 v1 实现范围

- `review_run`（MCP，worker）的后台进程与 `tsw review run`（命令行）共用一套执行逻辑。开轮之前先检查能检查的：调用者是 live 且目录一致的 worker；自评审未关闭（§9）；同步评审器的命令存在；Git 执行目录中 `head`、`base` 必须是真实提交（只把解析出的提交 ID 交给 git，选项形式的输入直接拒绝）；没有给 `base` 时取 `repositories.<repo>.base_ref`、`origin/HEAD`、`main` 等与 HEAD 的分叉点，取不到就要求显式指定。同一 attempt 同时只运行一轮（`locks/` 中的文件锁）。
- 开轮（`review_start`）后渲染 `runs/Txxx/aN/review/rK-request.md`（需要时连同 `rK-diff.patch`），调用评审器，结果写入 `rK.json`、调用信息写入 `rK-run.json`（范围、线程或会话 ID、请求与实际的模型、effort、是否续用），然后记录 `review_complete`。评审器报错、启动失败、超时、输出不是 JSON、不满足契约，或 `reviewed_head` 与本轮 HEAD 不一致（Git 缩写须解析为同一提交，非 Git 成果标识须完全相同）时，保存原始输出 `rK-raw.txt` 并记录 `review_fail`；开轮后的任何异常都以失败收尾。E02 重试沿用本轮落账的范围（MCP 显式重试见 §3.4，命令行再次运行即重试）；落账的范围同样要是执行目录中的完整提交（轮次可能是直接用 `review_start` 开的），否则不调用评审器、记录失败。
- 每轮请求都带当前 revision 的目标与验收原文；需求变更（E07）开启新周期后不续用旧线程，按新需求完整评审。
- 新一轮先检查自评审是否关闭（§9），关闭时不再检查评审器。同步 CLI 与异步 MCP 按同一规则解析：任务指定字段优先，其余取开轮时的全局默认；请求、实际调用和运行记录使用同一组值。适配器或模型改变时不续用上轮线程，重新评审完整范围。
- `review_start` 从任务与配置自行确定允许的评审器，不能由调用者扩大范围。任务有覆盖时只认合并后的适配器、模型和强度，不能用全局回退替代；无覆盖时保留原来的主选和回退规则。`review.started` 的 `reviewer` 记录所选 `session`、`model`、`effort` 以及开轮时允许的会话适配器集合。E02 重试沿用本轮三项值，不重读默认值改选。旧轮次缺强度时沿用原规则；已删除的 `claude-subagent` 开启的未完成旧轮次仍由当前配置的评审器重试，`rK-run.json` 记录实际调用。
- 提交和主会话复核时，按本轮记录的允许集合及本任务显式指定的字段核对评审，不与提交时的全局默认比较。升级前没有集合的旧轮次仅在任务没有覆盖时按旧开轮已校验的评审器记录核对，不能凭空补出缺失的评审。当前周期、最后一轮、HEAD、阻断项和 `finalize` 等要求不变（DN002 §4）。
- 默认评审器 `codex-app-server` 的进程与线程管理见 [CX004 §4](codex/CX004-reviewer.md)，`claude-headless` 见 [CC004](claude-code/CC004-reviewer.md)，`copilot-cli` 见 [CP004](copilot/CP004-reviewer.md)。
- `codex-exec` 尚未实现：配置为评审会话时 `review_run` 返回 `UNSUPPORTED`，不落账新的一轮。
- `claude-subagent` 已删除（T331）：配置中出现它时配置校验失败，错误信息给出改法（`roles.reviewer.session` 与 `plugins.sessions` 中改为 `claude-headless`，模型可沿用别名）；`review_run` 不再接受交回的结果（`round`、`result`、`error`、`agent_id` 参数与对应的命令行选项删除，[决定 0004](../decisions/0004-remove-claude-subagent-reviewer.md)）。

例如，甲没有覆盖，在默认的 A 上完成评审并定稿。乙指定 B，随后用户又把全局默认切到 B。甲仍可凭 A 的这一轮提交；甲若改了 HEAD 需要开新轮，才按 B 评审。乙始终用它指定的字段，两者不用轮流修改全局配置。

### 3.3 只读与隔离

- reviewer 只读，不能修改 worktree，不能 push，不能访问凭据目录。只读由会话适配器用宿主机制强制（沙箱、工具白名单），不靠提示。
- 评审包和结果由 tsw 写入该 attempt 的 `runs/Txxx/aN/review/`（worker 不直接写 `runs/`，见 DN015 §4）。
- 一次性线程与评审进程不进入调度、不绑定任务、不占用 `max_workers` 名额。每个 attempt 的 reviewer 线程只服务于该 attempt，不跨任务复用。
- 独立性：评审器有自己的上下文，只看到评审请求与它自己读到的文件，不继承 worker 的对话。与 worker 同一宿主的评审器（`claude-headless`）应选与 worker 不同的模型（相同时配置校验警告）。

此处原有的内容已移到独立文档：[DN041 评审模型的选择](DN041-reviewer-models.md)、[DN042 评审线程的归档](DN042-reviewer-thread-archive.md)、[DN039 一个任务的多个仓库](DN039-multiple-repositories.md)。

### 3.4 异步启动和续查（MCP 协议 2）

评审可能需要几十分钟，宿主的一次工具请求可能在 180 秒断开。两个宿主都提供下列接口，均限已绑定、目录一致的 live worker，任务和 attempt 从调用身份取得。一次 MCP 调用只做短操作，目标 1 秒内返回；锁竞争限时、忙时返回可续查的提示，不在请求内等 Git、生成 diff、等评审器或长轮询。

| 调用 | 含义 |
| --- | --- |
| `review_run(head?, base?, repos?, notes?, retry_of?)` | 保留原范围参数。受理后返回 `protocol: 2`、`job_id`、`status: starting`，不表示已经开轮或通过。拒绝交回结果的参数不变。 |
| `review_status(job_id?)` | 立即返回本 attempt 最新异步作业的快照；没拿到启动回执就省略 ID。没有作业返回 `idle`；指定的 ID 与最新作业不符时明确报过期，不冒充旧作业返回新结果。查询不启动评审、不重试。 |
| `tsw review status [--job-id ID] [--wait]` | 同一份快照。`--wait` 在命令行进程中定时续查至终态，打断等待不取消作业。`tsw review run` 保留同步结果和退出码，不作为异步作业的查询入口。 |

`starting` / `running` 时不处置意见、不改动评审范围。优先用 CLI 的 `--wait` 等待；只能用 MCP 时按回执的 `poll_after_seconds`（15 秒）间隔续查，断线重连先查再决定。开轮后给出 `cycle`、`round` 和落账的 `head`。终态如下：

| `status` | worker 按什么行动 |
| --- | --- |
| `completed` | 返回原有 `verdict`、`reviewed_head`、`findings`、`blocking`、`result_path`、`thread_id` 及适用的 `reviewed_repos`。只对当前周期有效；`blocked` 也是已完成的调用，不是评审通过。 |
| `failed` | 开轮前报错给出原因，不计轮次；开轮后返回已落账的 `outcome` 与错误。仅 `review.failed` 可用 `retry_of` 指明失败作业，在原轮重试；`review.unavailable` 上交，不自动循环。 |
| `superseded` | 需求或绑定已变，旧作业不能为新周期提供结论。按当前任务书和账本继续。 |

**一轮只审一次。** 幂等键为 `(task, attempt, cycle, round, head)`。开轮前用当前周期、预期轮号和请求范围先占位；后台把 Git 引用解析为完整提交，并固化主仓库与每个附加仓库的 `head`、`base` 和跳过原因（DN039 §2）。同参数重发返回已有作业，不能因 `notes` 变化、回执丢失或完成得快而另开一轮。进行中范围冲突明确拒绝。重复发送同一个 `retry_of` 只得到同一次重试；重试不重新选择范围、评审器或模型。E04、E06 后即使 HEAD 相同也按新的轮号办，E07 后按新周期办。

**升级与回退。** 以 `review_status` 是否在工具列表中区分新旧 MCP。依赖同步 `review_run` 结果的 worker、脚本与测试须改读终态；旧服务返回的同步结果仍可直接处置。等在途评审结束后按 DN030 更新，执行 `tsw host render`、重载 MCP 并重读 worker 说明，同步更新两个宿主的工具清单与渲染基准。旧版仍开着的轮次按账本续跑。回退前也先等在途作业收尾，再恢复上一版代码、重新渲染与重载；旧版忽略作业快照。无需改写历史事件或迁移配置。

### 3.5 后台进程与故障恢复

1. **受理**：在 `locks/` 用每个 attempt 的短锁串行登记，在 `runs/<任务>/<attempt>/review/` 原子替换最新作业快照。只保存本次调用所需的参数和定位信息，不落盘整份进程环境。启动独立的 tsw 进程，使用当前产品的代码和解释器，不从目标仓库导入代码，不继承 MCP 的标准流。宿主请求取消、stdio 关闭或服务重启不负责结束评审。
2. **执行**：后台复核作业 ID、worker 绑定、目录、周期与轮号，持有与同步 CLI 共用的 attempt 评审锁，执行 §3.2。启动占位有期限，迟到的进程不能接管已失效的作业。只在写入时持有数据目录写闸和账本提交锁。超时沿用评审器自身的配置，与 MCP 无关。沿用 `ProcessTree` 管理整棵评审器进程树：Windows 作业句柄关闭时清理，POSIX 用进程组和独立监护者在执行进程消失时清理；不凭快照里可能复用的 PID 杀进程。
3. **收尾**：以账本为准，先校验并写证据，再提交 `review_complete` 或 `review_fail`，最后发布终态；事件与本次作业关联。提交时再次核对轮次与周期，已作废的评审不得污染新任务状态。沿用 E01–E07，不新增任务状态；`starting` 等只是作业状态。
4. **进程异常退出**：操作系统释放文件锁，不按锁文件是否存在判断存活。下一次启动或查询发现启动超限或运行锁已释放而快照未收尾时，在互斥下对账：已有终态事件就恢复结果；从未开轮则报告启动失败；仍是本次未收尾的开放轮次才补一次 `review_fail`。区分同轮先前失败与本次失败，不重复消耗重试次数。写闸关闭或暂时拿不到锁时提示稍后续查，不把未落账的文件当成功，也不另起评审。

## 4. 输出契约

`config/schemas/review-result.schema.json` 约定评审器必须只输出如下 JSON：

```json
{
  "verdict": "changes_requested",
  "summary": "一段话总结",
  "reviewed_head": "4f1c2ab",
  "findings": [
    {
      "id": "F1",
      "severity": "high",
      "category": "correctness",
      "location": {"path": "src/ledger.py", "line": 120},
      "claim": "分卷封存后未清除 pending 标记，重启时会重复封存。",
      "evidence": "ledger.py:118-124 先写 manifest 后清 pending，二者之间崩溃即重入。",
      "suggestion": "调整提交顺序或在恢复时按卷字节比对去重。",
      "acceptance_item": "验收第 3 条：中断后可恢复且不重复"
    }
  ],
  "unverified": ["未能运行集成测试：缺少云端测试凭据"]
}
```

本轮评审了附加仓库时（DN039 §2）另有 `"reviewed_repos": {"workdeck": "8b2e91c"}`，原样填写请求给出的各仓库 HEAD；只有主仓库时不要求，也不检查。

| 字段 | 约束 |
| --- | --- |
| `verdict` | `pass` / `changes_requested` / `blocked`（无法评审，例如缺材料） |
| `severity` | `critical` / `high` / `medium` / `low` / `info` |
| `category` | `correctness` `security` `requirement` `test` `docs` `maintainability` `performance` |
| `evidence` | 必须指向可核实的位置或命令输出；没有证据的推测只能是 `info` |
| `acceptance_item` | 能对应到验收要求时填写，便于主控逐项核对 |

## 5. worker 处置规范

worker 不盲信评审意见，处置时先核实：

1. 评论的前提是否符合受支持的契约；
2. 实际入口与触发条件是否可达；
3. 影响是什么；
4. 哪些是事实证据，哪些是假设。

在此基础上权衡最小修复与复杂度、I/O 和维护成本。可以有据拒绝，但仅靠人工构造的测试或理论交错，不能当作生产问题；没有现网复现，也不能否定已证明可达的问题。

处置记录 `review/rK-decision.json`：

```json
{
  "round": 1,
  "cycle": 1,
  "reviewed_head": "4f1c2ab",
  "items": [
    {"finding": "F1", "action": "fix", "commit": "9a0d3e1", "verification": "test_ledger_recover_after_seal 通过"},
    {"finding": "F2", "action": "reject", "reason": "该入口仅在 --debug 下可达，生产配置禁止；见 config.py:44"},
    {"finding": "F3", "action": "defer", "reason": "性能优化，超出本任务验收范围", "follow_up": "建议新建任务"}
  ],
  "decision": "iterate",
  "next_head": "9a0d3e1"
}
```

决策规则：

| 情况 | 决定 |
| --- | --- |
| `verdict=pass`，或每个阻断项都已按 G-SUBMIT 处置（修复并验证、有据拒绝、主会话认定不成立、获批延后） | `finalize` |
| 有阻断项需要修复，本周期轮次 < 本周期有效预算 | `iterate` |
| 有阻断项需要修复，本提交周期预算已用完 | `escalate`：提交 `review.budget_exhausted`，列出未解决项、各轮记录与 worker 的建议，在本会话中问用户（超时转交主会话） |
| 阻断项需要延后（超出本任务范围或依赖外部） | `escalate`：提交 `review.defer_requested`，由主会话批准延后（列入已知问题）、要求继续修复或交给人类 |
| `verdict=blocked` 因缺材料 | 该轮不算有效评审（不满足 G-SUBMIT，也不能确认修复）；补齐材料后经 E06 以新的一轮重跑（计入本周期预算）；缺的材料自己拿不到时在本会话中问用户（`ask_user`） |
| 非阻断项 | worker 自行决定修复或 defer，不影响 finalize |

### 5.1 预算用完后由用户（或转交后的主会话）决定

worker 提交 `review.budget_exhausted` 时附上：未解决的阻断项与各轮处置记录、每轮评审 HEAD、worker 认为最合理的下一步，并在本会话中把这些写给用户。用户（或超时转交后的主会话，按 DN016 §5 的方式）常见的决定：

| 情况 | 典型决定 |
| --- | --- |
| 剩余问题清楚、每轮都在收敛 | 追加 1–2 轮（`review.budget_extended`） |
| 评审器反复提同一条意见，worker 的反驳有据 | 核实后认定意见不成立（`review.finding_overruled`），理由写入报告 |
| 问题真实但超出本任务范围 | 批准延后（`review.defer_approved`），列入已知问题，并建议新建任务 |
| 修复方向错误、来回修改不收敛 | 给出新的修复思路或收窄范围（`orchestrator.feedback`） |
| 需要改变验收标准、扩大范围，或主会话没有把握 | 转交后的主会话不代答，转达给用户或继续等待 |

主会话或用户的决定由 tsw 记入事件，并在 worker 的当前处置记录（`review/rK-decision.json`）中引用对应的决定 ID：追加轮次后 worker 继续 `iterate`；认定不成立或批准延后后，对应阻断项的处置记为 `overruled` / `deferred_approved`，worker 可以 `finalize`。

同一提交周期内主会话累计追加的轮次不超过 `review.orchestrator_extension_limit`（默认 3）；再需要追加只能交给人类。主会话的每个决定都记入 `DecisionRecord`，出现在主控验收报告与决定摘要中。

## 6. 主会话的复核

主会话在 G-ACCEPT 中复核评审，但不重新评审：

- 每轮请求、结果、处置文件齐全，且 `reviewed_head` 与提交历史一致；
- 最后一轮的 HEAD 等于提交 HEAD；多仓库任务另核对每个附加仓库的范围都在请求中，`extra_merges` 的 `merged_head` 等于最后一轮记录的该仓库 HEAD，没有评审的附加仓库有原因（DN039 §2）；
- 每条 `reject` / `defer` 的理由是否站得住，以及本任务中主会话自己作出的评审相关决定（追加轮次、认定不成立、批准延后）在验收时是否仍然成立。理由不足时走 T17，给出具体剩余工作；
- 评审覆盖了任务类型要求的范围（代码含测试与 diff，研究含结论与证据）。

主会话认为需要独立的二次审查时，可以要求 worker 用 `fresh` 线程再跑一轮全量评审，结果同样记入证据。

## 7. 报告中的呈现

worker 的 `result.md` / `result.html` 增加“自评审”一节：

- 轮次数和每轮的 verdict；
- 阻断项的处置一览（fix / reject / defer 及理由）；
- 最终评审 HEAD（多仓库任务按仓库列出，并写明不评审的附加仓库与原因）；
- 未能验证的事项。

只引用评审文件，不粘贴完整原文。

## 8. 成本与时间

- 每轮按本轮生效的推理强度（默认 `medium`）调用评审器。增量轮次复用线程，只审 diff，成本通常明显低于首轮。
- 每个提交周期最坏情况的调用次数为“本周期有效预算 × (`retry_limit` + 1)”。默认配置下，不经任何追加时为 3 轮 × 最多 3 次尝试；主会话追加受 `orchestrator_extension_limit` 限制，用户追加由用户逐次批准。主控退回（T17）或需求变更会开启新周期，轮次编号继续递增。
- 评审等待期间 worker 子会话保持工作（Stop hook 提示不要结束 turn），不会触发主会话唤醒。

## 9. 关闭自评审

用户可以选择不做自评审。主会话不能自行豁免，worker 不能改变开关。

- **优先级**：同一解析函数依次取任务覆盖（来源 `task`）、主仓库的 `repositories.<id>.self_review`、全局 `review.self_review`（默认 `required`）。任务授权见 DN003 §3.1，配置授权见 DN003 §7.2。
- **取值时机**：`task_read`、`context_task` 的 `self_review` 给出 `override`（继承时为 `null`）、当前 `mode` 和 `source`；任务书写明生成时的开关和来源。`review_run`（同步与异步）、`review_start` 在开新轮时检查，`submit` 在提交时检查。开轮和提交分别记录当时的 `mode` 与 `source`，不把任务书当作授权。
- **关闭时**：`review_run` 与 `review_start` 以 `self_review_off` 拒绝；worker 在 `executing`（或关闭前已进入的 `triaging`、`revising`）中直接 `submit`（T13）。G-SUBMIT 不检查评审条件（评审轮次、最后评审 HEAD、`finalize`、阻断项处置），其他条件照常：报告 md 与 html、合并与主分支 CI、live 说明、工作树。`worker.submitted` 记录 `review: {"mode": "off", "source": <生效的键>}`。
- **任务中途切换**：`task_update` 按 DN034 §1 增加 revision，立即重写现有会话的任务书，主会话通知 worker 重读。执行中开新周期，旧轮次保留，旧作业失效，不把迟到结果算入新周期；等待用户时保留问题，答复后开新周期；已提交的经 T17 撤回。切到 `off` 不再要求后续评审；切到 `required` 必须在新周期评审最终 HEAD 并定稿，哪怕 HEAD 没变。清除后按继承的模式执行。
- **仅改仓库或全局配置**：不改 revision，不重写已发任务书。无任务覆盖时，已开的轮次先按原约定收尾，重新开启后提交须有本周期的有效评审；已提交的不追溯。
- **报告与验收**：关闭时写明未做自评审的原因与来源，已有轮次仍列入报告。G-ACCEPT 复核当前 revision 的提交快照，不按后来的配置重算。任务覆盖须与快照的模式、来源一致；`off` 免评审证据，`required` 复核本周期最终 HEAD、定稿与阻断项。旧提交无模式记录时按 `required` 核验。
- **仓库自己的规则不变**：仓库要求的评审（例如 PR 须经独立评审才能合并）不因关闭 tsw 自评审而失效，worker 照仓库规则执行，tsw 不替仓库判断。
- **安装**：`tsw setup` 的评审器问题另有一个选项 `none`（不做自评审），选择它即写入 `review.self_review: "off"`（DN009 §6）。

## 附录 A：备选方案存档

| 事项 | 采用 | 备选与不采用的原因 |
| --- | --- | --- |
| 按任务选择评审器（T510） | 任务保存显式覆盖，每轮保存开轮时的选择 | 登记时冻结全部默认值会让未指定字段不再跟随配置；提交时重新读取全局默认会误拒已完成的评审；临时改写全局再还原不能隔离并发任务。 |
| 长评审与宿主请求时限（T481） | tsw 后台执行，MCP 启动与续查分开 | 只让 worker 改用同步 CLI 不能解决 MCP 调用方的超时；延长客户端超时依赖宿主；让 worker 自行运行模型再回填违反 §3。 |
| 没有 Codex 时的 Claude 评审器（§3.1，T331） | `claude-headless`：tsw 以 `claude -p` 启动只读进程，读回结果并记账（[CC004](claude-code/CC004-reviewer.md)） | `claude-subagent`（T325 实现，T331 删除，存档于 [CC004 附录 A](claude-code/CC004-reviewer.md)）：worker 用 Agent 工具启动插件提供的只读子代理，再把子代理的最终消息交回 `review_run`。当时用户在 T308 会话中选择子代理（M-T308-10：“claude 自己的reviewer用subagent做就可以了，不用专门用claude headless或者cli”）。删除的原因：结果经 worker 转交，worker 可以改写或伪造；tsw 也拿不到子代理实际使用的模型。用户 2026-11-21：“评审器由 tsw 自己启动并读回结果，然后记账，结果不经过 worker 的手。>> 核心点在这里。reviewer是由tsw启动的。所以codex和copilot-cli就都是对的。所以正确的改法其实是换回claude-headless， 由tsw启动，就行了？”“F-T325-3 转任务，删掉 claude-subagent” |
| 子代理结果的取回（T325，随 `claude-subagent` 删除） | worker 把子代理最终消息原文交回 `review_run` | 插件的 SubagentStop hook 从子代理记录中直接取结果：要解析宿主内部的子代理记录格式。两者都随子代理方式一起不再适用 |
| 关闭自评审的粒度（§9，T325、T516） | 全局、仓库与用户明确授权的任务覆盖 | 不允许主会话自行豁免；临时改仓库配置会影响并行任务；“可选评审”（做过的轮次仍约束提交）会使关闭后的行为取决于历史 |

其余各项已随所属章节移到：[DN041](DN041-reviewer-models.md)、[DN042](DN042-reviewer-thread-archive.md)、[DN039](DN039-multiple-repositories.md)。
