# CX006 Codex 宿主集成：插件、render、hooks、worker 承载与派发

- 状态：**已搁置**（2026-12-02，T371，[决定 0005](../../decisions/0005-shelve-codex-host.md)）。实现已从 main 撤回，保存在两个仓库的标签 `archive/codex-host-t371` 中；以后继续时，先读 §8。原状态：用户已确认（2026-11-30，T371，M-T371-1），S2 与 S3 已实现并合并（PR #111、#114），后撤回。本文以下各节描述的是标签中的实现，不是 main 上的行为
- 日期：2026-11-30
- 实现：[DN006 插件层](../DN006-plugin-layer.md)
- 相关：[CX001 Codex 上的会话与角色](CX001-sessions-and-hosts.md) · [CX004 Codex 评审器](CX004-reviewer.md) · Claude Code 的对应文档 [CC006](../claude-code/CC006-plugins.md)、[CC008](../claude-code/CC008-guardrails.md)

## 1. 范围

本文是 DN006 插件层在 Codex 上的实现：宿主集成 `codex`（插件、render 生成的说明、hooks 与护栏）与会话适配器 `codex-app-server` 承载 worker（创建、投递、找回、标题、分组、归档），以及派发、配置校验与能力声明怎样接入。宿主能力对照、角色组合与按调用 `_meta` 的身份解析见 CX001，本文不重复。

目标：在一个以 Codex 为主宿主的数据目录中，主会话是用户在 Codex 桌面 app 中打开的线程，worker 是 tsw 建的 Codex 线程；两者都经 tsw MCP 工作，经 tsw hooks 受护栏约束，在 Codex app 与 workdeck 中可见可写（workdeck 部分见其 DN016）。

不在本文范围（记为 follow-up）：

- Codex 上的例行会话（heartbeat 自动化，CX001 §3）：以 Codex 为主宿主的数据目录先关闭例行会话（`routine.enabled: false`），由主会话每轮 `sync` 与 `attention` 代替；
- `codex-app`（delegated，桌面 app 的 `create_thread`，CX013 §1.1）；
- Claude 主会话 + Codex worker、Codex 主会话 + Claude worker 的混合组合：配置校验拒绝（CX012 §3）。

证据标记沿用 CX001：**[实测]**、**[静态]**、**[推断]**；**[实测 Mn]** 为 §3 的实测（T371，codex-cli 0.163.0，证据在执行目录 `evidence/`）。

**不变**：现有 Claude Code 路径。新增行为只在 `plugins.host_integration` 为 `codex`、worker 的会话适配器为 `codex-app-server`、或进程带 `TSW_HOST=codex` 时生效；Claude 的 render 产物逐字节不变，有测试锁定。

## 2. 选用：一个数据目录一个主宿主

- `plugins.host_integration` 仍是单值，取 `claude-code` 或 `codex`（新增）。`codex` 时 `roles.orchestrator.session` 与 `roles.worker.session` 为 `codex-app-server`；评审器任选（推荐 `copilot-cli` 的 `grok-4.7`，CX001 §3）。
- 一个数据目录只为一个主宿主 render：Codex 的说明（`AGENTS.md`、`.agents/skills`）与 Claude 的（`CLAUDE.md`、`.claude/skills`）不同时生成，避免两套主会话同时以为自己该编排。切换主宿主是改配置后 `tsw host render`；旧宿主的生成文件由 render 删除（只删 render 自己写过的文件，按清单）。
- **试用与验收用单独的数据目录**：用户现有的数据目录继续由 Claude 主会话编排；Codex 的验收（T371 验收第 5 条）在新建的数据目录中进行（`tsw init`，`host_integration: codex`），任务指向一个试用仓库。两个数据目录的账本、租约互不相干；tsw MCP 按会话目录认领数据目录（`tsw-home.json` 的 `claim_sessions`），同一份插件同时服务两者。

此处原有的内容已移到独立文档：[CX012 Codex 宿主集成](CX012-host-integration.md)、[CX013 Codex 会话适配器](CX013-session-adapters.md)、[CX009 Codex 上的安装](CX009-install.md)。

## 3. 实测清单（实现前，需要用户同意）

以下实测需要在本机用真实 Codex 运行模型（GPT，低推理强度），在执行目录下新建的临时目录中进行。其中 M2 要让未经信任的探针 hooks 运行：在一个只为实测新建的空目录中用 `--dangerously-bypass-hook-trust`，或由用户在 Codex app 中信任探针 hooks；M3 要以 `danger-full-access` 运行线程（用户在 T369 的决定）。**这两项都需要用户在本任务中同意后才运行**（宿主的权限检查拒绝了未经确认的运行）。

结果（2026-11-30，用户同意后运行，证据在执行目录 `evidence/` 与 `probe/`）：M1、M2（含 hook 出错与超时，M2b）、M3 完成，结论写在 CX012 §1.1、§2、CX013 §2.2、§2.3；M4 完成守护进程与置顶两项，app 中的可见性留到 S3。

| 编号 | 实测 | 决定什么 |
| --- | --- | --- |
| M1 | Codex 插件：插件根目录变量、插件 MCP 条目能否带 `env` 与工具放行、本地目录作为插件来源安装与更新（在隔离的 `CODEX_HOME` 中，不碰用户配置） | CX012 §1.1、CX009 第 2 步走插件还是用户配置 |
| M2 | hooks：五个事件的输入字段（`session_id` 是否等于 `_meta.threadId`、`tool_name`、`tool_input` 形状）；PreToolUse 对 `apply_patch` 与 shell 返回拒绝时不执行、理由回到模型；SessionStart / UserPromptSubmit 的注入格式；Stop 阻止一次；hook 出错与超时时 Codex 怎样处理 | CX012 §2 的实现；规则强度能否升为 `enforced` |
| M3 | 承载：未运行的线程不在线程库中、不出现在 app；分离启动的 `codex exec resume` 在启动它的进程退出后跑完一轮；`--json` 中表示“已接受”的事件；`-c sandbox_mode` / `approval_policy` 生效 | CX013 §2.2、§2.3 |
| M4 | 守护进程：`codex app-server daemon` 在 Windows 上能否启动、桌面 app 是否连它；置顶与分组的协议方法；app 运行中标题与分组改动是否可见（后两项需要用户看 app） | CX013 §2.2 备选、CX013 §3 |

## 4. 测试层级

| 层级 | 覆盖 |
| --- | --- |
| unit | 宿主块的 render（Claude 产物逐字节不变、Codex 产物）；`apply_patch` 补丁头与 shell 命令的路径解析；能力声明与配置校验；权限映射 |
| component | `session_launch` 的顺序与恢复（替身 app-server 与替身 `codex` 命令：恢复文件在 / 不在、线程运行过 / 没有、active writer 改队列、不接受时 `not_created`）；`session_send` 的标记与 UserPromptSubmit 识别 |
| surface | 真实 stdio MCP 进程（`TSW_HOST=codex`）调用三个新工具；`tsw guard` 以 Codex 的 hook 输入运行（录制自 M2 的样本） |
| conformance | 替身 app-server 的请求形状（录制自实测）；`codex-app-server` 的 interactive 适配器满足 DN006 的会话适配器一致性测试（幂等、结果未知对账、错误码） |
| live | `codex-worker` 扩展为 `codex-dispatch`：隔离数据目录中由脚本扮演主会话调用 `attempt_start` → `session_launch`，worker 线程调用 `whoami`、`progress_note`、`session_send` 唤醒主会话；`codex-hooks`：M2 的样本场景（需要 §3 的同意）。都在本机，运行目录在数据目录之外 |

## 5. 阶段

| 阶段 | 内容 | 交付 |
| --- | --- | --- |
| S0 | 本文与 CX001、DN006 的修订；workdeck 的 DN016 | 设计 PR，用户确认后合并 |
| S1 | §3 的实测 M1–M4（需用户同意），结果回写本文 | 并入 S2 的 PR |
| S2 | 插件与 render（CX012 §1）、hooks 与 guard（CX012 §2）、`session_launch` / `session_send` / `session_apply`、能力与配置校验（CX013 §2–§3）、Dashboard 的会话链接、测试与 live | 实现 PR |
| S3 | `tsw setup` 的 Codex 安装（CX009），删除 POC 的用户配置条目（用户确认）；单独数据目录中的验收：用户在 Codex app 与 workdeck（含手机）看到主会话与 worker、worker 挂在主会话下 | 实现 PR 与用户实测 |

S2、S3 可以合并为一个 PR；workdeck 的阶段见 DN016，W1（列表、树、对话、`parent` 以 tsw 为准）可与 S2 并行，S3 的验收需要 workdeck 的 W2（消息）已合并。

## 6. 风险

| 风险 | 处理 |
| --- | --- |
| worker 用 `danger-full-access`，hooks 不生效时没有宿主层兜底 | CX012 §2.4：hooks 状态在 `whoami` 中可见；`unseen` 时按 advisory 核对写入范围；验收用单独的数据目录与试用仓库 |
| Codex 的协议与命令行变化（实验性的 app-server） | 替身录制自实测；live 场景在每次升级 Codex 后运行；实测版本写进本文 |
| G6 让用户以为 worker 没有建成 | 结果与汇报写明需要重启；workdeck 立即可见 |
| 用户级 MCP 让所有 Codex 线程都启动 tsw | 与 T369 POC 相同：未知会话只开放 `whoami`，不写任何东西 |

## 7. 实现记录（T371，S2、S3）

实现按本文进行，下面是实现中确定的细节与和正文不同之处：

| 位置 | 实现 | 理由 |
| --- | --- | --- |
| CX012 §1.2 worker 说明 | 数据目录只有一份 `roles/worker.md`，为配置的主宿主展开；`attempt_start` 的一致性检查比较副本与来源按该宿主展开的内容 | 一个数据目录只有一个主宿主（§2），不需要每个宿主一份 |
| CX012 §1.2 skill | Codex 得到 `tsw-orchestrate`、`handle-input`、`task-intake`、`gh-account`、`tsw-update`、`tsw-demo`；`teams-chat` 不生成 | Teams 渠道经例行会话收回答复，Codex 上的例行会话尚未实现（§1） |
| §2 切换主宿主 | render 把自己写的文件记在 `tsw-home.json` 的 `host_files`，切换后的 render 只删除另一宿主记下的文件；`.claude/settings.json`（与用户的规则合在一起）与 `roles/worker.md` 不删 | 本改动之前 render 的数据目录没有记录，切换时不删任何旧文件 |
| CX012 §1.1 `update_plugin` | Codex 的插件缓存中已有 `task-steward-local` 的副本时才运行 `codex plugin add task-steward@task-steward-local`；没有时只报告，安装由 `tsw setup` 的 `codex` 步骤完成（CX009）；S3 起另核对市场登记的来源（CX009 第 8 条） | 安装插件要登记市场，属于用户确认的安装流程 |
| CX012 §1.1 marketplace 与插件清单 | 字段按 Codex 插件格式写出（`marketplace.json` 的 `plugins[].source` 为本地路径，插件 `.mcp.json` 带 `default_tools_approval_mode: approve`）；格式没有在本机实测之外再核对 | S3 的安装与用户验收核对 |
| CX012 §2.1 Stop | Codex 数据目录的主会话 Stop hook 不提醒补充备用会话与例行会话，也不提示“由 workdeck 消息开始的一轮不能建会话”；预启动的提醒指向 `session_launch` | Codex 没有派发窗口（CX012 §3），不需要备用会话池 |
| CX013 §2.1 第 3 步 | 侧栏分组按 `cache/codex-section.json` 中的 ID 先用 `threadSection/list` 核对，列不出时重建；移动失败（分组已删）时重建一次 | 协议的分组列表方法没有实测 |
| CX013 §2.2 承载 | `codex exec resume` 由一个分离启动的小脚本（`tsw/host/codex_turn.py`）运行，它等 Codex 结束后写 `.done`；Windows 上分离并脱离作业对象（不允许时只分离） | `.done` 需要在 tsw 进程退出后由别的进程写；脚本不启动任何常驻服务 |
| CX013 §2.4 `session_send` | worker 发给主会话的一轮不带 `-c` 覆盖（沿用主会话线程自己的模型与权限）；主会话发给 worker 的一轮带 worker 的模型与权限 | CX012 §2.4：主会话线程不使用 `danger-full-access` |
| CX013 §2.5 `session_apply` | 先 `session_check`（`thread/read` 的当前标题），再按结果改名或归档并 `session_record`；`action` 与 `session_check` 给出的下一步不同时不动，返回下一步 | 与 Claude 主会话的步骤一致，记账走同一组工具 |
| CX012 §3 Dashboard | `codex-app-server` 会话在 Dashboard 显示会话名、线程 ID 与 `codex resume <ID>` 文本，没有链接 | Codex 桌面 app 没有深链接（CX018） |
| §4 live | `codex-dispatch` 的前提是 Codex 中已安装本检出 render 出的插件（S3）；worker 线程经插件得到 tsw MCP；D3 只认投递记录为 accepted、且这一轮的输出有 `turn.started` 与 `turn.completed` 的唤醒 | live 工具不写 `~/.codex` |
| CX013 §2.1 第 5 步、CX013 §2.3 | 每次第一轮投递有固定的投递 ID 与输出文件，启动前记进恢复文件；承载脚本 `codex_turn.py` 运行 Codex 前独占创建 `<投递>.claim` 认领它，认领不到的不运行 Codex、在 `<投递>.lost` 记下自己并退出。重试：已开始的记为接受；结束而没有开始的不接受（app 持有线程时改经队列，每次投递至多一次，启动队列命令前记下 `queue`）；还没有被认领的为同一次投递再启动承载脚本，绝不新建投递；限时内没有任何承载脚本认领时 tsw 作废认领（`void`）并记 `not_created`；已被认领而没有结果的、队列命令可能已运行的，只按关联标记核对，找不到就返回 `unknown`（保留恢复文件、不记 `not_created`）；`codex queue` 超时同样是 `unknown`；prompt 写在投递旁的 `.prompt` 中由承载脚本读入，不经管道；启动替代承载脚本失败时只有 tsw 作废认领成功才记 `not_created`（评审 r1 F1、F4，r2 F8，r3 F10、F11） | 结果未知时重新投递会让 worker 收到两次第一条消息；承载脚本由分离的子进程创建输出文件，父进程中断后不能凭“没有输出文件”断定它没有运行 |
| CX013 §2.1 第 1 步、CX013 §2.4、§2.5 | `session_launch`、主会话的 `session_send` 与 `session_apply` 在任何 Codex 命令之前核对调用者持有本机有效的调度租约（同其他主会话写工具）；worker 的唤醒不要租约，但只能发给持租主会话（评审 r1 F2） | 没有租约的主会话不能建线程或投递 |
| CX013 §2.5 `thread/read` | 只有 app-server 明确说线程不存在（错误信息含 not found 等）才算会话不存在；其他失败报告为查询失败，不记录，之后可以重试（评审 r1 F3） | 真实的错误文字没有实测，从严匹配 |
| CX011 列表 | `TSW_HOST=codex` 时 `tools/list` 一律按目录列出，调用没有 `_meta` 线程时是未知会话，继承来的 `CLAUDE_CODE_HOST_SESSION_ID` 都不用（评审 r1 F5） | 从 Claude 会话中启动的 Codex 会把它传给 tsw |
| CX012 §3 Dashboard 发给会话的话 | Dashboard 对 worker 问题的答复在 Codex 数据目录中作为 worker 线程的一轮投递（在它的会话目录、带 worker 的模型与权限，同 `session_launch`）；验收对话框的 follow-up 选择与「新建任务」作为主会话线程的一轮投递（`codex exec resume`，app 持有线程时 `codex queue`），原样保留 Dashboard 的首行标记、不加 `<tsw-session-message>`（是用户的话，DN018 §4）；结果未知时为 `unknown`、不自动重发；页面显示线程 ID 与 `codex resume <ID>`；主会话 hook 的提示改为在这一轮用 `attempt_start` → `session_launch` 派发（评审 r9 F15、F16）；`codex queue --message` 带多行文字时，Windows 上的 `codex.cmd`（npm 或转发脚本）改为直接启动它转发的程序，否则 cmd.exe 会在第一个换行处截断；无法解析的批处理文件对多行文字不发送 | Claude 的收件箱管道在 Codex 上不存在 |
| CX009 安装（S3） | 按 CX009 实现：`tsw/host/codex_install.py`（`config.toml` 的表删除、`codex` 命令行与 app-server 的读取）与 `tsw setup` 的 `codex` 步骤、核对与卸载；宿主问题加入 `codex`；`tsw setup` 的 render 用安装所用的解释器与检出；`update_plugin` 先核对市场登记的来源 | 用户 2026-11-30 决定在本任务中完成 S3（M-T371-3）；卸载只移除安装加入的内容，与 DN009 §10 一致 |
| CX012 §1.2 与 PR 评审 | Codex 的 `handle-input` 与 `tsw-demo` skill 中 Claude 专用的工具与命令改为宿主块（`session_send`、`$tsw-orchestrate`），Claude 的输出逐字节不变；测试覆盖 Codex render 写出的每个说明文件。Codex worker 第一轮的 prompt 以关联标记行开头、其后是 worker 说明，hook 把这一组合认作主会话写的 prompt，不记为用户的话 | PR #111 的 Copilot 评审 |

## 8. 搁置状态与从这里继续（T371，2026-12-02）

PR #111 与 #114 合并后，在用户的真实 Codex 上运行 live 场景 `codex-dispatch` 与安装验收时，发现了下面的问题。用户决定先撤回、归档（[决定 0005](../../decisions/0005-shelve-codex-host.md)）。继续时从标签 `archive/codex-host-t371` 开始：本仓库与 workdeck 各有一个，workdeck 的 Codex 提供器在其 DN016。

### 8.1 MCP 中启动的一轮会被调用方 Codex 一起结束（未解决）

- 现象：live `codex-dispatch` 的 D3 中，worker 用 `session_send` 唤醒主会话，投递已被接受，主会话的一轮也开始了（`turn.started`），但几秒后停住，此后再无输出，也没有写 `.done`。同一时刻 worker 的那一轮结束了。
- 原因（实测，codex-cli 0.172.0，Windows）：Codex 把 MCP 服务器放在不允许脱离（breakaway）的 job 中。在 `codex exec` 与 `codex app-server` 中，由 MCP 工具启动子进程时，`CREATE_BREAKAWAY_FROM_JOB` 都返回 `ERROR_ACCESS_DENIED`；退回到不脱离的启动方式后，子进程在 `codex exec` 退出、或 app-server 关闭时被一起结束。对照组：由模型的 shell 命令启动的子进程可以脱离，在 `codex exec` 退出后继续运行。
- 影响：
  - `session_send`（worker 到主会话）：被唤醒的那一轮在 worker 这一轮结束时被结束，几乎总会发生；
  - `session_launch` 与 `session_send`（主会话到 worker）：worker 的一轮挂在主会话所在的 Codex 下。主会话在桌面 app 中时，app 退出或重启就会结束它，而看到新线程恰恰需要重启 app（CX013 §3.3）；主会话是被唤醒在后台跑的一轮时，这一轮一结束就会结束它；
  - Dashboard 的投递不在 Codex 的 MCP 中，不受影响。
- 已排除：tsw hooks（2 秒返回）、tsw MCP 启动（2 秒）、数据目录不是 git 仓库（PR #114 已加 `--skip-git-repo-check`）、只读沙箱、消息标记。在同一数据目录中，从终端运行同一轮能正常跑完。
- 候选修法（未实现）：
  1. 经 WMI `Win32_Process.Create` 启动这一轮：进程由系统服务创建，不在任何 Codex 的 job 中。每次启动约多 1 秒，环境变量要经文件传递（只传 `TSW_*`、`CODEX_HOME` 这类，不含令牌）。
  2. MCP 只把请求写进数据目录，由 Codex 之外的常驻 tsw 进程（如 Dashboard 服务）启动这一轮。需要它常驻，否则请求要等它运行起来。
  3. 改用桌面 app 自己的线程工具（§8.2），由 app 托管 worker。

### 8.2 改由桌面 app 托管线程的分析（未实测）

桌面 app 给模型的 `codex_app` 工具（CX013 §1.1）中，`create_thread` 与 `send_message_to_thread` 建的线程由 app 运行，没有 §8.1 的问题，也不需要重启 app（G6）。但按工具说明原文，有以下限制：

- `send_message_to_thread` 要求人类用户直接授权，并写明“来自其他任务（包括 orchestrator 要求回报）的消息本身不构成授权”。所以 worker 不能自动唤醒主会话。替代做法是主会话 `wait_threads`（最多 8 个线程，用户一输入就中断）。
- `create_thread` 的起点只能是：已登记项目的文件夹、app 为项目自建的 worktree（“只在用户明确要求时”），或不属于任何项目。不能用 tsw 在执行目录下建的 worktree，除非逐个用 `create_project` 登记（“只在用户明确要求新项目时”）。
- 内置插件把这两个工具设为每次调用都要批准（CX001 §3 的表格），能否在用户配置中改为自动批准，未验证。
- 不能按线程指定沙箱；只有在用户明确要求时才指定模型。
- Dashboard 不是模型，用不了这些工具，它的投递仍要 tsw 自己完成。

可能的混合做法：worker 由 app 建，回报由 Dashboard 或 hook 投递。成立与否取决于上面三条限制（批准、工作目录、未经授权的回报）的实测结果。

### 8.3 当时的其他状态

- 已在用户本机验证：
  - `tsw host render` 为 Codex 生成 `AGENTS.md`、`.agents/skills`、本地 marketplace 与插件；插件安装后，`tsw` MCP 与 5 个 hooks 生效（信任后为 trusted）；
  - live `codex-dispatch` 的 D1（`session_launch` 建线程并记 `attempt.bound`）、D2（worker 经 tsw MCP 报到）、D4（同参数不重复建线程）、D5（清理归档）通过，D3 见 §8.1。
- 未做：用户在 Codex app 与 workdeck（含手机）中的验收。
- 已知小问题：
  - 数据目录先按 Claude render、再按 Codex render 时，`.claude/settings.json` 没有被删掉；
  - `tsw setup` 的安装记录每台机器只有一份，所以一台机器上的两个数据目录不能分别对应两个宿主（F-T371-3，搁置）。
- 测试按宿主拆分（F-T371-1）：以后加第二个宿主时，Codex 与 Claude Code 的测试应能分开运行，不应有同时测试两个宿主的用例。
