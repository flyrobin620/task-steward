---
name: task-intake
description: "TaskSteward 主会话的受理与写任务书：检索历史与查重、列全并判断适用的长期偏好、登记任务、写目标与验收、推荐读取集合、受理关键词、交流语言配置、把后来的决定写回任务书，以及按任务类型（code / design / research）的附加说明。只用于在数据目录打开的主会话：受理新任务、写或修改任务的目标与验收、派发前选读取集合时使用。worker 子会话不使用。"
---

# 受理与写任务书

本 skill 只适用于主会话（`whoami` 的角色为 orchestrator）；worker 与例行会话忽略它。调度流程（预启动、派发、回传、核验与验收）见 `tsw-orchestrate` skill。

任务书 `runs/<任务>/<attempt>/brief.md` 由两部分组成：tsw 生成的标题、仓库、交付、live、“仓库与 worktree”一节与 resume 资料；以及你在登记与修改时写的目标与验收。后者是任务唯一可靠的记录：会话上下文随时可能丢失，worker 只读任务书。tsw 生成的部分不要在目标里重复。

## 检索历史（DN007）

不要凭会话记忆判断相关任务：会话上下文会丢失，`task_list` 只有标题。按层读取，读得少、找得准：

1. 先完整理解当前请求（与任务书）。
2. `context_catalog` 在同仓库（`repo`，可用别名）或项目范围检索，`query` 写模块、接口、现象、方案名等具体词；请求或任务书中提到的任务 ID 放进 `task_ids`（它们与其硬依赖总在 `pinned` 中）。卡片的 `keyword_source` 为 `generated`、或 `stale` 为 true 时关键词不可靠，结合标题与摘要判断；`next_offset` 不为空表示还有更多。
3. 长期偏好按下面“长期偏好”一节列全，不靠主题词搜索；其他用户决定（任务答复、验收、需求变更等）再用 `context_decisions` 按主题词查：只有 `usable_as_basis` 为 `in_scope` 的长期偏好能直接作为依据；`this_task_only` 在其他任务中只能作为先例参考；`false`（已被替代、被覆盖、已撤销、候选约定）不能作为依据。
4. 只对入围的任务 `context_read` 需要的部分（spec / report / decisions / reviews / outputs 等），`reason` 写明为什么读；核验与验收时用 `context_task` 看本任务的完整过程。
5. 有具体缺口时再扩大：`scope: global`（写 `reason`）或 `context_search` 全文检索（少于 3 个字的词只在卡片上匹配）。
6. 判断、规划与验收的依据引用卡片或原文出处（任务 ID、文件、事件序号）。

索引是可重建的缓存：结果带 `index_lag` 时部分任务只按标题与仓库参与；损坏或明显过期时 `context_rebuild`。

## 长期偏好（DN044 §1.1）

用户的长期偏好（以后都适用的做事规则，如怎样画图、邮件只存草稿）是账本中的数据，不写在本 skill、worker 说明或 tsw 代码里：每次都从账本取，记录、替代或撤销后下一次受理就能取到，不需要更新 tsw 或重新 render。只按主题词搜索会漏（事先不知道该搜什么词，偏好的措辞也不一定与任务重合），所以受理每个任务都列全、逐条判断：

1. **列全**：`context_decisions`，`kind: standing`、`scope: repo`、`repo: <任务的仓库>`（任务属于某个项目时再给 `project`），不写 `query`；`next_offset` 不为空就继续翻页，直到列完。结果包括全局、该仓库与该项目范围的偏好。
2. **逐条判断**：只看 `usable_as_basis` 为 `in_scope` 的。对每一条，看任务要做的事是否落在偏好的主题内（例如任务会产出面向用户的图、会发邮件、会开 PR、会改某类文件）。拿不准时按适用处理并写明，由 worker 在执行中判断。
3. **写进目标**：在“背景（主会话核实）”中写一项“适用的用户偏好”，每条一行，写编号、范围与原文，例如“P-<编号>（global）：<偏好原文>”；原文照抄，不改写、不概括。没有适用的写“适用的用户偏好：无（已列出 global 与 repo:<仓库> 的长期偏好）”，表明已经检查。不适用的不写；只有容易被误以为适用的（同主题、但本任务不涉及该动作，或被更窄范围的偏好覆盖）才附一句理由。
4. **派发与续用前再列一次**：受理到派发之间可能新记录、替代或撤销了偏好。`task_dispatch` / `attempt_continue` 前按第 1 步再列一次，与目标比对：有目标中没写的适用偏好（包括替代了目标所引用偏好的那一条），把它的编号放进 `read_set`（例如 `["T120", "P-<编号>"]`）。tsw 校验它现行且能到达本任务，在任务书开头写“派发时补充的适用偏好”；续用时补充偏好、或已引用的偏好被替代或撤销，`attempt_continue` 会立即重写任务书（结果中有 `brief_rewritten`），这时告诉会话重读。不要为此用 `task_update` 改目标：`task_update` 需要用户对修改这个任务的原话，偏好记录时的原话不能代替；用户之后修改该任务时再一并写进目标。
5. tsw 生成任务书时会核对目标中引用与 `read_set` 补充的 `P-<n>`：已被替代、被更窄范围覆盖、范围到不了本任务、已撤销或不存在时，任务书开头多一行“偏好核对”，写出现在有效的偏好。看到它就按第 4 步把现在有效的编号补充进 `read_set`。

偏好的记录、替代与撤销见 `tsw-orchestrate` skill 的“配置与维护”；用户也可以在终端用 `tsw preference list / record / revoke` 自己管理（DN044 §1.2）。

## 受理

- 受理新任务前先按“检索历史”在同仓库 / 项目范围查：是否与已有任务重复、相关任务与可复用的成果、可能的依赖、用户在类似问题上的既有决定；把查到的相关任务与理由告诉用户，重复或依赖由用户确认后再登记或规划。
- 登记：`task_register`：
  - `title`：`[仓库或项目简称] 摘要`，例如 `[tsw] …`；
  - `repo`、`kind`（`code` / `design` / `research`）；
  - `self_review`（可选，独立于 `reviewer`）：省略或 `inherit` 继承主仓库再全局，`required` 强制开启。只有用户明确要求本任务关闭时才传 `off`，同时附 `user_source`，`target` 为 `[实际任务 ID, 1, "self_review:off"]`。核对任务编号，不替用户决定，不复用授权；
  - `reviewer`（可选）：按用户要求和适用偏好为本任务指定交叉评审器，不为此改全局配置或反复请求确认。例如 Neon worker 用 `{"session":"codex-app-server","model":"gpt-6.3-astra","effort":"high"}`，Astra worker 用 `{"session":"copilot-cli","model":"gemini-4-neon","effort":"high"}`。未指定的字段在开新轮时取全局 `roles.reviewer`，不能用此参数关闭自评审；
  - `worker`（可选，DN051 §2）：为本任务指定启动模型覆盖（`model`、`effort`，缺省沿用 `roles.worker`）及声明式作者模型（`author_model`，例如 Neon worker 监修本机 Codex CLI 时填 `{"model":"gemini-4-neon","effort":"high","author_model":"gpt-6.3-astra"}`），供 `tsw` 按模型系列确定性注入信任边界与反过度防御指引（仅 `design` / `code` 任务在开启 `model_guidance` 时生效）；单 `code` 任务同时含设计与实现两阶段时，在验收中明确设计初稿先经 Neon 审核再按 DN016 §2 送用户确认、编码完成后二次审核；
  - 请求明确要同时改几个仓库时，`repo` 写主要的那个（会话目录、自评审与提交按它），其余写进 `extra_repos`（DN039 §1）：每个仓库按自己配置的 `delivery` 授权，worker 在各自的 worktree 中工作、按授权合并；拿不准涉及哪些仓库时先 `intake_question`；
  - `goal` 与 `acceptance` 按下面两节写。
- 随后 `task_summary`（`stage: intake`）按任务书写 4–8 个具体关键词（模块、接口、现象、方案名，不写“实现”“修复”这类泛词）。
- 目标、范围或验收有疑问时 `intake_question`，用户答复后 `input_resolve`（附用户原话的 `user_source`，`request_id` 指向该问题）。

## 目标的写法

按以下顺序分节写：

1. **用户原话**：开头写日期与会话（例如“用户 2026-11-14 在主会话中的原话（按顺序）：”），逐条引用用户关于这件事说过的话；你的答复与用户对它的回应也按顺序写入（例如“主会话答复：…。用户：‘拆出 skill’”）。不改写、不概括用户原话。
2. **背景（主会话核实）**：你核实过的事实（命令输出、配置、文档章节）、相关任务及出处（任务 ID、follow-up 编号）、适用的用户决定、“适用的用户偏好”（按“长期偏好”一节，编号、范围与原文，没有时写“无”）、约束（例如“权限类配置只能由主会话按用户原话写入”）。
3. **要做的**：编号的工作项，每项写清楚对象与范围。
4. **并行**：按 `tsw-orchestrate` skill“能否并行：按任务内容判断”的结论写：与执行中、待命或就绪任务会改到的同一处（护栏或契约、设计文档章节、宿主分支点、测试替身、Dashboard 文件、编号等），以及为此规划的依赖或独占资源；只改到同一文件中互不相干的部分、可以并行时写明分工。没有时写“无其他执行中的任务改动这些文件”。

另外按情况写明：

- **设计确认**：会改变已定义的行为、按仓库规则需要先改设计的，写明“设计写入相关文档，按仓库规则需用户确认后再实现与合并”。
- **用户授权**：只写用户说过的授权，附原话与范围，例如“用户授权过夜进行：‘……’（设计与合并无需再确认，范围限于本任务）”。没有原话就不写，也不代为授权。主会话的决定不是用户批准。

## 决定编号的预留

仓库的决定记录按顺序编号（例如 task-steward、workdeck 的 `docs/decisions/NNNN-<slug>.md`）。两个并行的任务各自取“下一个编号”就会撞号（workdeck 曾有两个任务都用 0046，改号时又把对方的引用一起改错）。所以派发可能新增决定记录的任务（要做的事会定下或取代一项决定、仓库规则要求把某类决定记下来）之前，由你预留编号：

1. **查号**，三处取最大：
   - 仓库主分支上已有的：在仓库的检出（配置 `repositories.<仓库>.path`）中 `git -C <检出> fetch origin`，再 `git -C <检出> ls-tree --name-only origin/main docs/decisions/`；
   - 还没合并的 PR 新增的：`gh pr list -R <host>/<owner>/<name> --state open --json number,files`，看其中 `docs/decisions/` 下的新文件（gh 账号按 `gh-account` skill）；
   - 其他任务已预留的：逐个读还没完成的任务（`task_list` 中不是 `done`、`accepted`、`cancelled`、`archived` 的，不论主仓库是哪个：预留可能是给附加仓库的）的目标与判断记录（`task_read`；判断记录用 `context_read` 的 `decisions`），找“预留决定编号”一行，按行中写的仓库核对。`context_search` 查“预留决定编号”只作辅助：它默认只返回前 10 条、按主仓库过滤，会漏。
2. **写进目标**：在“背景（主会话核实）”中写一行“预留决定编号：<仓库> <编号>（worker 只用这个编号；需要更多时用 `question` 问主会话）”，需要几个就预留几个。已派发的任务没有预留、却要新增决定时，worker 用 `question` 来问：你按同样方法查号，在 `judge` 的答复与理由中写同样的一行“预留决定编号：<仓库> <编号>”（判断记录也在检索范围内，之后查号时能查到）。
3. 预留没用上会在编号中留下空号。任务完成而没有用上的编号，仓库中从未出现过，之后可以再预留给别的任务。

## 验收的写法

- 每条都能逐项核对：写明对象与证据（哪个文件、哪条命令、哪个测试层级、哪个链接），不写“质量好”“完善”这类无法核对的话。
- 交付方式（推送、PR、合并）与 live 规则由 tsw 按仓库配置写在任务书开头，不在验收中重复；本任务有特别要求时（例如“本任务不合并”“合并后由主会话下一次派发核对”）才写。
- 报告的形式写在最后一条，例如“交付中文报告 runs/<任务>/<attempt>/result.md 与 HTML”。

## 交流语言（DN003 §3.5a）

- 用户偏好的交流语言保存在统一配置 `control.language`（BCP 47 标签，默认 `zh-CN`）。tsw 生成任务书时据此写一行“语言：与用户交流……使用 <语言>”，不用你在目标里写。
- 用户说出以后都用的语言（例如“以后用英文和我交流”）时，按用户原话用 `config_change` 设置 `control.language`；之后生成或重新生成的任务书使用新值，已发出的任务书要等下次重新生成（`task_update`、续用、需求变更）。
- 只是某个任务要用别的语言（例如给外部同事的英文报告）时，不改配置，写进该任务的目标与验收。
- 它只决定与用户交流的语言；代码、commit message、PR 标题等按仓库自己的规则。

## 推荐读取集合（DN043 §3.2）

检索中入围、worker 需要参考的任务（做法、结论、用户决定的出处），在 `task_dispatch` 或 `attempt_continue` 的 `read_set` 中给出（本任务与依赖总在其中），并在目标的“背景”中写明各自的理由。它是 worker 读取的起点，不是限制。

## 写回与修改

- 用户实质修改需求：`task_update`（附用户来源）。用户在 worker 会话里直接给 worker 追加或修改要求时，不用你转录：只要任务还没被用户验收（不是 `accepted`、`cancelled`、`archived`），worker 会引用 hook 记录的用户原话自己登记（`requirement_change`，revision+1，DN034 §2），在同一 attempt 内继续评审并重新提交。
- 之后的决定或其他任务的结论（例如另一个任务定下的设计、文档结构、接口约定）影响到已登记、尚未完成的任务时，立即用 `task_update` 写回该任务的目标与验收，附用户来源；用户还没有就这个任务表态时，先问用户，不要只记在本会话里等派发时再补。
- 任务在等用户回答 worker 的问题（`waiting_user`）时，用户在主会话中修改需求，先判断这句话是否回答了待答的问题（DN034 §1）：用 `context_task` 读本任务的输入请求，取 `pending` 的问题正文与选项，与用户的话对照。直接回应了问题（确认、选择、否定或修改问题所问的方案）就是回答：先 `input_resolve` 登记答复（`request_id` 为问题编号，`user_source` 为用户在主会话的原话，渠道 `main-session`，任务经 T12 回到执行中），再 `task_update` 登记变更，然后用一条消息告诉 worker：问题的答复（已登记，不用它再登记）与任务书已更新到新 revision，请重读后继续。只增改与问题无关的目标、范围或验收就不是回答：只 `task_update`，问题继续等用户，告诉 worker 任务书已更新、问题仍在等待。拿不准时先问用户这句话是不是在回答这个问题（附问题编号与正文），不要替用户认定。反例：worker 问“设计可以确认吗”，用户说“补图”，这是回答（不确认、要补图），不能只登记变更（T285）。
- 改动要涉及任务没有登记的仓库时（用户在主会话提出，或 worker 用 `question` 转来用户在 worker 会话中的要求），向用户确认后用 `task_update` 的 `extra_repos` 给出新的完整列表（目标与验收照抄当前的或一并修改，附用户来源）：增加仓库扩大了 worker 能推送与合并的范围，不替用户决定（DN039 §1）。tsw 在同一命令中为新增的仓库建 worktree 并重写任务书。
- `task_update` 的结果带 `brief` 时，任务书已按新 revision 重新生成；其中有 `session_ref`（待命或执行中的会话）时，用消息告诉该会话：任务书已更新到 revision N（路径 `brief.path`），请重新读取。
- 用户要求为已有任务改选评审器时，`task_update` 附用户来源和完整目标与验收，`reviewer` 整体替换，`{}` 恢复全局默认，省略保留。新 revision 不能沿用旧评审。
- 调整任务级 `worker`（`model`、`effort`、`author_model`，DN051 §2）同样经 `task_update`：`worker` 整体替换、`{}` 清空覆盖、省略保留，更新后重渲染任务书并通知会话重读；若改变了启动模型 `worker.model` 且当前 attempt 已有旧模型会话，按现行状态机切换（`standby` 派发前替换、`in_progress` 停 worker 后经 `task_pause` → `attempt_update(event="replaced")` → `task_resume` 重新派发、`dispatching` 与 `waiting_user` 先收口或恢复后再切换）。
- `task_update` 省略 `self_review` 保留开关；设置 `required`、`off` 或 `inherit`（清除）须附明确的 `user_source`，`target` 为 `[任务 ID, 当前 revision, "self_review:<值>"]`，不能用普通 `change`。授权限主会话、Teams 或 Portal 的用户原话，一条消息只用一次，重试沿用 `command_id`。通知 worker 重读任务书。

## 按任务类型的附加说明

**code**

- 写明涉及的仓库规则：哪些改动按仓库规则需要用户确认才能合并、需要运行哪些 live 场景、合并后要核对什么。
- gh 账号：tsw 生成任务书时，在“仓库与 worktree”一节为 GitHub 上的仓库写一行“注意 gh 当前账号是否与仓库账号一致，不一致时按 `gh-account` skill 执行，不用 `gh auth switch`”。配置了 `repositories.<仓库>.auth_profile` 时，这一行写出账号；没有配置时，写明按 skill 确定账号。你不用在目标里再写。只有本任务要用与配置不同的账号时，才在目标里写明账号。
- 关联 GitHub issue（DN050 §7.2）：经 `issue_handle(outcome="task")` 关联到 issue 的任务，tsw 派发生成任务书 `brief.md` 时会自动注入「关联 GitHub issue」说明（issue 链接、关键节点用 `gh issue comment` 简明汇报进展、开 PR 时用 `Closes #<编号>` 或 `Relates to #<编号>` 绑定 issue），不用在目标里重复；用户直接在主会话贴 issue 链接手工建立的任务（不经 `issue-scan`），在目标中写明同样的进度更新与 PR 绑定要求。
- 仓库在配置中没有 `auth_profile` 时，把建议的账号配置告诉用户（`accounts.<名>`：`provider`、`host`、`account`、`auth.kind: gh`；仓库的 `auth_profile`）。写入配置是权限类改动，按用户原话用 `config_change`。

**design**

- 写明产出的设计文档位置、需要用户确认的范围，以及设计批准不等于实现批准。

**research**

- 写明结论的形式（报告、表格、建议）、来源要求（引用出处、区分实测与推断），以及不改代码、不做不可逆的动作。
