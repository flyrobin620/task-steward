# CC006 Claude Code 插件

- 状态：设计草案（T242 r2 自 DN006 拆出；T243 增加 CC019 例行会话与 CC014 §2 `teams-chat` 渠道；T250 例行会话启动后分离，R1 结论更正；T251 增加 §3 会话能用到的 skill、MCP 与插件、仓库任务的 worktree；T256 CC014 §1 与 human_channels 的关系，CC016 问题流程 skill，CC014 §2 渠道 skill、富文本卡片；T276 CC012 §1 worker 说明由 render 放入数据目录、放在 worker 会话 prompt 开头；T272 CC037 worker 会话的标题与归档；T302 CC037 §2 待命前缀、任务归档后归档会话；T279 §4 gh 账号 skill 与受理与写任务书 skill；T282 CC012 §1 插件不一致时由主会话经用户确认运行 `host render`；T283 CC030 §1 自我更新的载入时机与生效方式，CC022 Dashboard 常驻服务；T287 §4.2 受理与派发时检查长期偏好；T293 CC019 §2 teams-replies 列出最后修改时间、已判定消息记在 `teams_checked`；T305 CC012 §1 安装与改指插件来源见 CC009；T309 CC018 §2 workdeck 插件 manifest；T344 §3.3 新 attempt 接手原 worktree；T367 CC031 终端一条命令的自我更新 `tsw host update`；T381 §3.3 附加仓库的 worktree 与任务书；T387 §3.3 自评审同时评审附加仓库的 worktree；T391 CC030 §1.3、CC031 更新 skill 先预览再快进、更新的时机；T398 CC033 关闭 Claude app 时自动更新，CC022 任务 XML 加每分钟的重复触发，提议；T395 CC019 §2、§3 chat 监视项 `chat-watch` 的取数、通知与 auto 模式规则）
- 日期：2026-11-08
- 实现：[DN006 插件层](../DN006-plugin-layer.md)
- 相关：[CC001 Claude Code 上的会话与 hooks](CC001-sessions-and-hooks.md) · [CC004 Claude Code 评审器](CC004-reviewer.md) · [CC008 Claude Code 上的护栏](CC008-guardrails.md) · [CC009 Claude Code 上的安装](CC009-install.md)

## 1. 范围

本文是 DN006 插件层在 Claude Code 上的实现：宿主集成 `claude-code`、会话适配器 `claude-app` 与 `claude-headless`、`in-session` 渠道的记录方式、例行会话（DN019）与 `teams-chat` 渠道。插件接口与能力声明见 DN006。

与 Claude Code 耦合的设计元素及其归属的插件类型：

| 设计元素 | Claude 实现 | 归属 |
| --- | --- | --- |
| 主会话与 worker 的指令、skill、工具注册 | `CLAUDE.md`、`.claude-plugin`、skills、`.mcp.json` | P1 |
| 写入范围、危险命令拦截、结束前检查 | Claude Code hooks | P1 |
| 创建、续用、停止、观察 worker 会话 | `start_session`、`SendMessage`、`list_sessions`、`get_session`、`stop_session` | P2 |
| 唤醒主会话 | worker→当前持租主会话 `send_message(session_id=<wake.session_id>)`、side-sessions-event | P2（唤醒能力） |
| 派发窗口与预启动（G-WINDOW、attempt `standby`） | 只有用户本人的 turn 能在任务目录创建会话；任何 turn 都能给已有会话发消息 | P2（能力声明） |
| 权限模式名称 | `default` / `acceptEdits` / `auto` / `bypassPermissions` | P2（映射表） |
| 评审器 | Codex App Server 一次性线程 | P2 的 oneshot 能力 + `roles.reviewer.session` |
| 待答问题的投递与回收 | 用户在子会话直接答复；转交后按配置的人类渠道通知（如 Teams 自聊 `teams-chat`，CC014 §2） | P3 |
| 例行会话的定时运行 | 会话内定时任务 `CronCreate` / `CronDelete`，`clear_session` 清空上下文（CC019） | P2（`timer` 能力） |
| 例行会话空跑不唤醒主会话 | 主会话启动后 `detach_session`（CC019 §1） | P2（`detach` 能力） |
| 控制根 = 私有 Git 仓库 | ledger、runs 随仓库提交 | P4 + 数据目录 |

此处原有的内容已移到独立文档：[CC012 Claude Code 宿主集成与 hooks](CC012-host-integration-and-hooks.md)、[CC013 Claude Code 会话适配器](CC013-session-adapter.md)、[CC014 Claude Code 上的人类渠道](CC014-channels.md)。

## 2. 委托操作示例

派发 T241 的 worker（Claude app 宿主），DN006 §4 的委托操作：

```json
{
  "operation_id": "op-T241-a1-g1-start",
  "kind": "session.start",
  "task_id": "T241",
  "attempt": "a1",
  "generation": 1,
  "action": {
    "neutral": "start_worker_session",
    "tool": "mcp__ccd_session__start_session",
    "params": {
      "initiation": "user_asked",
      "context": "fresh",
      "cwd": "<数据目录>/work/T241/a1/example-app",
      "use_worktree": false,
      "name": "t241-a1-g1",
      "model": "claude-opus-5-5",
      "effort": "high",
      "permission_mode": "auto",
      "prompt": "按 runs/T241/a1/brief.md 执行。工具、评审与回传协议见 brief 第 1 节。",
      "background": "为 example-app 的报表页增加 CSV 导出：在任务 worktree 中实现服务端流式导出接口与界面上的导出按钮，支持十万行分页与导出链接过期，补齐单元测试与端到端测试，完成后用配置的评审器自评审，再按 brief 提交报告。"
    }
  },
  "expects_receipt": {"fields": ["session_id"], "on_unknown": "reconcile_by_name"},
  "expires_at": "2026-11-05T12:00:00Z"
}
```

回执：

```json
{"operation_id": "op-T241-a1-g1-start", "outcome": "ok", "result": {"session_id": "local_6c1f…"}, "evidence": "tool result"}
```

此处原有的内容已移到独立文档：[CC019 Claude Code 上的例行会话](CC019-routine.md)、[CC016 Claude Code 主会话的问题流程 skill](CC016-question-flow-skill.md)、[CC014 Claude Code 上的人类渠道](CC014-channels.md)。

## 3. 会话能用到的 skill、MCP 与插件；仓库任务的 worktree

T251 依据实测与官方文档（[skills](https://code.claude.com/docs/en/skills)、[memory](https://code.claude.com/docs/en/memory)、[permissions](https://code.claude.com/docs/en/permissions)、[plugins/loading](https://code.claude.com/docs/en/plugins/loading)）确定，用户 2026-11-09 确认。分发（把 skill、MCP、插件放到哪里）由各仓库的 owner 与用户（对数据目录）自己维护，tsw 不做。

### 3.1 宿主的发现规则

| 来源 | 规则 |
| --- | --- |
| 项目 skill（`.claude/skills/`） | 从会话目录逐级向上查找，到 git 仓库根（链接 worktree 为 worktree 根）为止；不在 git 仓库中时一直向上。会话目录之下的子目录中的 skill 在第一次读写其中文件时加载 |
| `CLAUDE.md`、`.claude/rules/` | 从会话目录逐级向上加载，不受 git 仓库根限制；子目录中的在读写其中文件时加载 |
| `AGENTS.md` | 由内置插件 `cc-plugin-agents-md` 读取；默认只在会话目录及上级都没有 `CLAUDE.md` 时读。数据目录有 `CLAUDE.md`，所以它之下的会话都不会自动读仓库的 `AGENTS.md`（仓库 `CLAUDE.md` 用 `@AGENTS.md` 引用时除外） |
| `.mcp.json` | 从会话目录与上级目录发现（实测，不受 git 仓库根限制）；使用前按路径记录批准 |
| 项目设置（`.claude/settings.json`：`enabledPlugins`、hooks、权限规则等） | 只读会话目录本身，没有上级回退 |
| 用户范围的 skill、MCP、插件 | 所有会话 |

信任：不在 git 仓库中的目录，信任覆盖其子目录，但不覆盖嵌在其中的 git 仓库；worktree 的信任按其主检出计算。用户实测：在数据目录下 task-steward 的 worktree 中新开会话，没有弹出信任确认（主检出已信任）。主检出从未信任过的仓库，第一次可能弹出，由用户确认一次（或先在 app 中打开该仓库）。

### 3.2 各会话能用到什么

| 来源 | 主会话（数据目录） | 例行会话、没有 worktree 的 worker（执行目录） | 仓库任务的 worker（会话目录 = worktree） |
| --- | --- | --- | --- |
| 用户范围的 skill、MCP、插件（含 task-steward） | 可用 | 可用 | 可用 |
| 数据目录的 skill | 可用 | 可用 | 宿主不加载；任务书列出名称、说明与路径，worker 直接读 SKILL.md |
| 数据目录的 `CLAUDE.md`、`.mcp.json` | 可用 | 可用 | 可用 |
| 数据目录的项目插件 | 可用 | 不可用 | 不可用 |
| 仓库的 skill、`.mcp.json`、项目插件、hooks 与设置、`CLAUDE.md` | — | — | 可用（按仓库自己的配置） |
| 仓库的 `AGENTS.md` 等指令文件 | — | — | 宿主不自动读；任务书要求读并遵守（§3.3） |

要给所有会话用的插件装在用户范围；数据目录的项目插件只对主会话生效。

### 3.3 tsw 的做法

- **worktree**：任务的仓库在配置中有本机 git 检出（`repositories.<id>.path`）时，`attempt_start`（预启动或派发）在执行目录下创建 `<执行目录>/<仓库 id>` 的 git worktree：分支按 `worktrees.branch_pattern`，基线为 `base_ref`，未配置时取远端默认分支（`<remote>/HEAD`、`<remote>/main` 等第一个存在的）。创建前 `git fetch` 一次（失败不阻止创建，事件记录 `fetched`）。
  - worktree 在记录事件之前创建：路径上已有别的内容（`worktree_conflict`）或 git 失败（`worktree_unavailable`）时拒绝，不记录事件。同一 attempt 的后续代次沿用已有的 worktree；已有同名分支时用它。
  - **接手**（DN002 §5.4，T344）：新 attempt 的执行目录是本任务较早的 `replaced` / `closed` attempt 记录的目录（不给 `workdir` 时的缺省），且 `<执行目录>/<仓库 id>` 已是所配置仓库的 worktree、检出在一个分支上时，沿用这个 worktree 与它当前的分支：不按 `branch_pattern` 建新分支，不 fetch、不切换分支、不动工作区，未提交与未跟踪的改动保留。用当前分支而不是原 attempt 创建时的分支，是因为原 worker 可能已切到别的分支（例如合并后修 CI 的新 PR）。
    - 有多个较早 attempt 记录同一目录时，接手编号最大的那个。
    - `worktree` 字段的 `created` 为 false、`base` 为空，`taken_over` 记录被接手的 attempt。
    - 任务书的会话目录一行写明沿用哪个 attempt 的 worktree 与分支、未提交的改动保留，要求 worker 先看 `git status` 与 `git log` 了解现场。派发写任务书时与 `attempt_start` 用同样的判断，所以任务书写的分支就是会话实际所在的分支。
    - worktree 处于分离 HEAD、不是所配置仓库的 worktree，或路径上是别的内容时，照旧拒绝（`worktree_conflict`），主会话按 T10 暂停或改给新的执行目录。原目录中没有 worktree 时照常创建（分支按 `branch_pattern`）。
  - `attempt.start_requested` 的 `worktree` 字段记录路径、分支、基线、是否新建与是否 fetch 成功。执行目录（`workdir`）仍是 `<执行目录>`，报告草稿与可写范围不变。
  - MCP 返回的 `cwd` 是 worktree，主会话用它创建 worker 会话。
  - 没有可用检出（未配置 `path`、目录不存在、不是 git 仓库）时不建 worktree，会话在执行目录中启动，任务书写明原因。
  - **附加仓库**（DN039 §1，T381）：任务登记了附加仓库时，每个有本机检出的附加仓库同样建 `<执行目录>/<仓库 id>` 的 worktree（同一分支名，各自的基线与 fetch），规则与上面相同：任何一个失败都拒绝、接手时各自沿用、记在 `attempt.start_requested` 的 `extra_worktrees` 中。会话目录与 MCP 返回的 `cwd` 仍是主仓库的 worktree。认领备用会话时附加仓库的 worktree 由 `attempt_start` 直接创建（会话只自己建它要移进去的主仓库 worktree，DN038）。需求变更增加附加仓库时，`task_update` 在重写任务书之前为它建 worktree。
- **任务书的“仓库与 worktree”一节**（仓库已配置时生成）：
  - 会话目录与分支（或没有 worktree 的原因），不要另建 worktree 或 clone；报告写在执行目录。
  - 仓库指令文件：`repositories.<id>.instructions`（相对仓库根的路径列表），未配置时默认 `AGENTS.md`、`CLAUDE.md`、`.github/copilot-instructions.md`；worker 开始前完整阅读并遵守，改动子目录前也读该子目录中的同名文件，报告写明读了哪些。各仓库的列表由主会话经 `config_change` 维护。
  - gh 账号（T279，F-T279-1）：仓库在 GitHub 上（`provider: github`，或没有 `provider` 但写了 `repository`，且 `auth_profile` 指向的账号没有写明别的提供方）时写一行。配置了 `auth_profile`、指向 `provider: github` 的 `accounts` 条目时，写出账号、主机与配置项，要求用 gh 建 PR、合并、查看 CI 或推送之前核对 gh 当前账号，不一致时按 `gh-account` skill 只对一条命令选择账号（skill 已渲染到数据目录时附它的绝对路径）；没有配置时写明按该 skill 第 1 节确定账号。都写“不用 `gh auth switch`”。其他提供方（如 Azure DevOps）不写。
  - 有 worktree 时列出数据目录的 skill（`tsw-orchestrate`、`handle-input`、`task-intake`、`teams-chat` 只用于主会话，不列；`gh-account` 列出，§4.1）。
  - 附加仓库（DN039 §1）：主仓库之后每个附加仓库一小节，写 worktree 与分支（或没有 worktree 的原因）、仓库指令文件、gh 账号与该仓库的交付授权，并写明自评审同时评审这个仓库（合并的 PR head 须等于最后一轮评审记录的该仓库 HEAD，DN039 §2）、附加仓库合并后同样等合并提交的 CI、`submit` 用 `extra_merges` 记录。
- **评审**：`review_run` 在 worktree 中评审，按其中的提交确定范围；有附加仓库时同时评审每个附加仓库的 worktree（`<执行目录>/<仓库 id>`，各自的范围），评审器仍在主仓库的 worktree 中启动（DN039 §2、§1）。
- 数据目录的 `CLAUDE.md` 不变，不为 `AGENTS.md` 原生加载改写它（用户决定）。
- `worktrees.root` 在 `claude-code` 宿主中不使用（字段保留）；`worktrees.work_dir` 仍是执行目录的默认位置。

### 3.4 Codex（记录，未实现）

TaskSteward 目前只把 Codex 用作评审器。Codex 从项目根（默认以 `.git` 为标记）到会话目录读取 `AGENTS.md`，`.agents/skills` 的查找也在这个范围内；MCP 只来自 `config.toml`（用户级或受信任项目的 `.codex/config.toml`），不读 `.mcp.json`。以后实现 Codex worker 时，会话目录同样应是仓库 worktree；数据目录的 skill 与 `AGENTS.md` 在 worktree 中同样读不到，需要由任务书列出。

此处原有的内容已移到独立文档：[CC037 Claude Code 上 worker 会话的标题与归档](CC037-worker-session-titles.md)。

## 4. gh 账号 skill 与受理与写任务书 skill（T279）

用户 2026-11-14 的要求：不包装成 tsw 命令，把“用哪个 gh 账号、怎样只对一条命令生效”直接写进一个只用于 Claude Code、由 `tsw host render` 安装到数据目录的 skill；同时把主会话写任务书的规则从 `tsw-orchestrate` 拆成单独的 skill，并在其中要求 code 任务的任务书写明 gh 账号的注意事项。

### 4.1 `gh-account`

**问题**：本机 gh 在同一主机上登录了多个账号（例如 github.com 上的企业托管账号与个人账号），活动账号只有一个，而且是全局的。gh 没有按单条命令指定账号的参数（2.104.0 核实）。T275、T276、T278 的 worker 在个人仓库上建 PR、合并时被企业托管账号拒绝；`gh auth switch` 能绕过，但它改的是全局活动账号，并行的其他会话会在不知情时换了账号（F-T278-1）。

**来源与安装**：来源 `tsw/host/gh_account_skill.md`，`render_instructions` 写到数据目录 `.claude/skills/gh-account/SKILL.md`。主会话、例行会话与不在 git 仓库中的 worker 由宿主加载；仓库 worktree 中的 worker 看不到数据目录 skill（§3.1），由任务书“仓库与 worktree”一节按路径列出（它不在只给主会话的名单中），worker 直接读取。只有 Claude Code 宿主生成它。

**内容**：

1. **确定仓库的账号**，按顺序取第一个有的：任务书写明的账号；配置 `repositories.<仓库>.auth_profile` 指向的 `accounts.<名>`（`host`、`account`，DN003 §3.4；主会话用 `config_show` 查看）；仓库 `owner` 与某个已登录账号同名时取该账号。都没有时问用户，不猜。
2. **核对当前账号**：`gh auth status --hostname <host>`（只看 `Active account`，不加 `--show-token`）；必要时 `gh api --hostname <host> user --jq .login` 看某条命令实际用的账号（`gh api` 不带 `--hostname` 时总是问 github.com）。当前活动账号就是仓库账号时，直接运行，不加前缀。
3. **只对一条命令生效的两种做法**：

   | 做法 | 写法 | 优点 | 缺点 |
   | --- | --- | --- | --- |
   | A（推荐）`GH_TOKEN` | `GH_TOKEN="$(…)" gh <命令> …`（完整写法见表下） | 不需要准备，任何会话、任何目录都能用；令牌只在这一条命令的子进程环境中，不进入命令行参数与输出；账号未登录时以 401 失败 | 命令里有一次取令牌的命令替换；`gh auth status` 看到的是环境令牌而不是账号；GitHub Enterprise Server 主机要用 `GH_ENTERPRISE_TOKEN` |
   | B `GH_CONFIG_DIR` | `GH_CONFIG_DIR="<目录>" gh <命令> …` | 命令里不取令牌；对应 DN003 已有的 `accounts.<名>.auth.config_dir` | 需要用户事先准备每个账号的 gh 配置目录（复制 `config.yml` 与 `hosts.yml`，把该主机的 `user` 改为该账号；令牌仍在系统钥匙串中），目录在数据目录之外、worker 的可写范围之外；令牌以明文存放在 `hosts.yml` 的机器上复制会多一份凭据；登录状态变化后副本可能过时 |

   A 的完整写法：`GH_TOKEN="$(gh auth token --hostname <host> --user <账号> || echo none)" gh <命令> …`。选定 A 为推荐做法：它不要求任何准备，也不在执行目录或数据目录写入任何文件（用户 2026-11-14：“用 gh token 然后配 env 然后执行”）；账号配置中写了 `auth.config_dir` 时可以用 B。命令替换必须放在双引号里。`|| echo none` 不能省（T279 评审 F1，实测）：账号没有登录时 `gh auth token` 失败、替换为空，gh 把空的 `GH_TOKEN` 当作没有设置，回退到活动账号执行；有了它，gh 以无效令牌请求，401 失败。每条需要该账号的 gh 命令各自带前缀，不 `export`。写操作之前先核对一次：带同样前缀的 `gh api --hostname <host> user --jq .login` 必须恰好是该账号，否则停下、请用户自己登录该账号。
4. **git push 用哪个账号**：git 不经 gh 认证，而是用自己的凭据助手（本机为 Git Credential Manager，github.com 上存有多个账号时按用户名选择）。推送时用 `git -c credential.username=<账号> push …` 只对这一条命令指定账号；远端 URL 已带用户名时以它为准。凭据助手是 `gh auth git-credential` 时，同样用做法 A 的前缀。推送被拒并显示别的账号名时，就是账号不对。T279 实测：同一条 `git push --dry-run`，`credential.username=flyrobin620` 时通过，`credential.username` 为企业托管账号时被拒（“Permission … denied to <企业账号>”，403）；`GH_TOKEN` 前缀下 `gh api user` 返回 flyrobin620，不加前缀时返回活动账号。
5. **禁止**：
   - `gh auth switch`、`gh auth login` / `logout`、`gh config set`（全局，影响并行会话）；`git config --global` 改凭据设置，或把用户名、令牌写进远端 URL；
   - 输出、记录或保存令牌：`gh auth token` 单独运行、`--show-token`、`echo $GH_TOKEN`、`export GH_TOKEN`、把令牌写进文件、命令行参数（如 `-H "Authorization: …"`）、URL、报告或提交；
   - 在执行目录或 worktree 写 `.claude/settings*.json`、`.env` 一类设置或环境文件来固定账号（app 会对每个新任务再要求信任，CC010 §2、CC008 §6）。
6. **合并**：`GH_TOKEN="$(gh auth token --hostname github.com --user <账号> || echo none)" gh pr merge <编号> -R github.com/<owner>/<name> --squash` 单独运行，不与其他命令用 `;`、`&&`、`|` 连接，不加 `cd` 前缀；这是 worker 说明与 auto 模式规则“TaskSteward Worker Merge”认可的唯一前缀（CC008 §6）。

**账号配置**：给仓库写 `auth_profile` 是权限类配置（DN003 §7.2），由主会话按用户原话 `config_change`；skill 只读取，不修改配置。

### 4.2 `task-intake`（受理与写任务书）

**来源与安装**：来源 `tsw/host/task_intake_skill.md`，`render_instructions` 写到数据目录 `.claude/skills/task-intake/SKILL.md`；只用于主会话，任务书不列出它（§3.3）。

**为什么单独成 skill**：任务书由两部分组成：tsw 生成的标题、仓库、交付、live、“仓库与 worktree”与 resume 资料，以及主会话写的目标与验收。后者是任务唯一可靠的记录，原来散在 `tsw-orchestrate` 的“检索历史”“受理与规划”里，主会话实际遵循的约定（目标以用户原话开头等）没有写下来。拆出后 `tsw-orchestrate` 只保留调度流程，在受理、写目标与验收、写回需求变更时引用它，不重复内容。

**为什么仍放在 Claude Code 宿主中渲染**：规则本身只涉及 tsw 工具，与宿主无关；但主会话的说明是按宿主分发的（Claude Code 读项目 skill），与 `tsw-orchestrate` 一样由宿主集成生成。其中引用 `gh-account` 的一条只在 Claude Code 上成立。以后增加别的宿主时，由该宿主的集成以自己的方式分发同一份来源，并换掉宿主专有的引用。

**内容**：

1. 检索历史（原 `tsw-orchestrate`“检索历史”全文）与受理前的查重、依赖、既有决定。
   长期偏好不靠主题词搜索（DN044 §1.1）：受理时 `context_decisions` 以 `kind: standing`、`scope: repo`（项目任务加 `project`）、不写 `query` 列全能到达本任务的偏好并翻完分页，逐条判断；派发与续用前再列一次，目标中没写的适用偏好把编号放进 `read_set`，由 tsw 校验后写进任务书开头的“派发时补充的适用偏好”（不用 `task_update` 改目标）。skill 只写这些步骤，不写任何具体的偏好；偏好从账本读取，记录后下一次受理即可用，不需要重新 render。偏好的管理（记录、替代、撤销与 `tsw preference` 命令，DN044 §1.2）写在 `tsw-orchestrate` 的“配置与维护”，task-intake 只引用。
2. 登记：`task_register` 的标题（`[仓库或项目简称] 摘要`）、类型、目标与验收；随后 `task_summary`（`stage: intake`）写 4–8 个具体关键词（模块、接口、现象、方案名，不写泛词）；有疑问时 `intake_question`。
3. 目标的写法：
   - 以用户原话开头：日期、在哪个会话，按顺序逐条引用；主会话的答复与用户对它的回应也按顺序写入。
   - “背景（主会话核实）”：主会话核实过的事实、相关任务与出处、既有决定、约束；其中“适用的用户偏好”逐条写编号、范围与原文，没有时写“无”（tsw 生成任务书时核对这些编号，DN044 §1.1）。
   - “要做的”：编号的工作项。
   - “并行”：同时执行、可能改到相同文件或资源的任务，没有时写“无”。
   - 设计确认：会改变已定义行为、需要先改设计的，写明“设计按仓库规则需用户确认后再实现与合并”。
   - 用户授权：只写用户说过的授权，附原话与范围（例如“用户授权过夜进行，期间设计与合并无需再确认”）；不代为授权。
4. 验收：每条可以逐项核对（有对象、有证据），不写“质量好”一类无法核对的话；交付方式与 live 规则由 tsw 写在任务书开头，不重复。
5. 交流语言：用户偏好的语言在配置 `control.language`，由 tsw 写进任务书（DN003 §3.5a），主会话不在目标中重复；用户说以后都用别的语言时按原话 `config_change`，只是某个任务要用别的语言时写进该任务的目标。
6. 推荐读取集合：检索中入围、worker 需要参考的任务，在 `task_dispatch` / `attempt_continue` 的 `read_set` 中给出，并在背景中写明理由（DN043 §3.2）。
7. 写回：之后的决定影响已登记、尚未完成的任务时，立即 `task_update`（附用户来源），已有会话时告诉它重读任务书（原 `tsw-orchestrate` 的两条）。任务在等用户回答 worker 的问题时，先判断用户的话是否回答了问题：是回答就先 `input_resolve` 再 `task_update`，与问题无关时只 `task_update`、问题继续等待，拿不准时问用户（T292，DN034 §1）。
8. 按任务类型的附加说明：
   - code：写明涉及的仓库规则（需要用户确认的改动、live 场景）。gh 账号的注意事项由 tsw 写在任务书的“仓库与 worktree”一节（§3.3，按 `auth_profile`），主会话不再手写；仓库没有配置 `auth_profile` 时，把建议的账号配置告诉用户，按用户原话 `config_change`。
   - design：产出的设计文档位置、需要用户确认的范围。
   - research：结论的形式、来源要求，不改代码。

此处原有的内容已移到独立文档：[CC030 Claude Code 上的自我更新](CC030-self-update.md)、[CC031 Claude Code 上的 tsw host update](CC031-host-update-command.md)、[CC033 关闭 Claude app 时自动更新](CC033-update-on-app-close.md)、[CC022 Dashboard 常驻服务（Windows）](CC022-dashboard-service.md)、[CC018 Claude Code 中的 workdeck 消息与插件 manifest](CC018-workdeck.md)。

## 附录 A：接手原 worktree 的备选方案（T344，存档）

§3.3“接手”采用方案 A。

| 方案 | 内容 | 未采用的原因 |
| --- | --- | --- |
| A（采用） | 沿用原 worktree 与它当前的分支，不动工作区 | — |
| B | 在原 worktree 中按 `branch_pattern` 从当前 HEAD 切出新分支（如 `tsw/t001-a2`），未提交的改动随之保留 | 原 attempt 已开的 PR 在旧分支上，新分支要另开 PR；多一次 git 写操作，切换失败时还要处理半途的现场 |
| C | 沿用原 attempt 创建时记录的分支，worktree 当前分支不同时拒绝 | 原 worker 合法地切到别的分支（例如合并后修 CI 的新 PR）时无法接手 |
