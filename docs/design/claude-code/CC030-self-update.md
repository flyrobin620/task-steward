# CC030 Claude Code 上的自我更新

## 1. 自我更新：载入时机与生效方式（T283）

DN030 §1 的原则在 Claude Code（Windows 上的 Claude app）中的做法。依据是用户与主会话 2026-11-15 的实测（T282 合并后的那次更新）与官方文档（[mcp](https://code.claude.com/docs/en/mcp)、[plugins/loading](https://code.claude.com/docs/en/plugins/loading)、[plugins/cli-reference](https://code.claude.com/docs/en/plugins/cli-reference)、[skills](https://code.claude.com/docs/en/skills)、[hooks](https://code.claude.com/docs/en/hooks)、[settings](https://code.claude.com/docs/en/settings)）。

### 1.1 各类内容何时载入

| 内容 | 何时载入 | 拉取 / render 后怎样生效 | 依据 |
| --- | --- | --- | --- |
| `tsw` 命令行 | 每次新起进程，从产品仓库导入（可编辑安装，DN015 §1） | 拉取后立即生效 | 设计 |
| hooks 的逻辑（`tsw guard`） | 每次 hook 新起进程，经插件副本中的启动器从产品仓库导入 | 拉取后立即生效 | 设计；实测 |
| hooks 的事件与匹配（插件 `hooks/hooks.json`）、启动器 `bin/tsw_launch.py`、MCP 注册（`.mcp.json`） | 属于插件副本；会话启动时从它的 `CLAUDE_PLUGIN_ROOT` 读取 | render 更新副本（`claude plugin update`）后：新会话、重启 app；hooks 也可由用户输入 `/reload-plugins` | 官方 plugins/loading；实测 `/reload-plugins` 输出 “Reloaded: 2 plugins · 10 skills · 6 agents · 4 hooks · 0 plugin LSP servers” |
| tsw MCP server | 会话启动时启动的常驻进程（`tsw_launch.py mcp`），从插件副本启动、从产品仓库导入；之后的 `git pull` 改不到它 | 只有新会话或重启 app。`/reload-plugins` 不换 MCP（输出中没有 MCP 一项，进程仍是旧版本，新工具不出现）；`/mcp` 的 Reconnect 只能由用户在交互界面操作，app 中未验证 | 实测：主会话的 MCP 曾停在 11-12 的提交而仓库已更新；重启 app 后只剩一个用新提交的 tsw MCP 进程，T272 的 `session_check` 等工具出现；不重启 app 新建的会话直接用最新安装的插件（T282 worker 的 MCP 在 render 4 分钟后启动，用的是新副本） |
| 数据目录的 skill（`.claude/skills/*`） | 宿主监视 skill 目录，改动在会话内生效；已调用的 skill 正文留在对话中，不会重读 | render 后由主会话用 Read 重读已调用过的 SKILL.md（无影响） | 官方 skills；实测 `/reload-skills` 没有增减 |
| 数据目录的 `CLAUDE.md` | 会话开始、`/clear`、`/compact` 时读取 | 按 `update.instructions`：`compact` / `clear`，或随重新加载 | 官方 memory、hooks（`/clear` 以 `source: clear` 触发 SessionStart） |
| 数据目录的 `.claude/settings.json`（允许规则） | 宿主自动重新载入设置文件 | render 后即生效 | 官方 settings |
| 用户设置中的 auto 模式规则 | 用户设置；宿主自动重新载入（官方未单独说明 `autoMode`） | 由 `tsw setup` 安装且同意维护用户设置的机器重跑 `tsw setup install`；其他机器由用户在终端运行 `tsw host update`（CC031，先备份、按规则名替换）。T367 前由用户按 `tsw host install-hint` 手工更新 | 官方 settings |
| worker 说明 `roles/worker.md` | 新 worker 会话的 prompt 开头 | render 后新 worker 直接用；已有 worker 由 hook 在下一轮提示重读（CC012 §1） | 设计 |
| Dashboard 常驻服务 | 服务进程启动时导入 | `tsw dashboard restart`（CC022） | 设计 |

### 1.2 生效方式与谁来做

主会话不能输入斜杠命令（`/reload-plugins`、`/compact`、`/clear`、`/mcp` 都只能由用户在输入框中输入），也不能重启 app 或自己。

| 方式（DN003 §3.6） | 主会话能做吗 | 做法 | 注意 |
| --- | --- | --- | --- |
| `restart_host`（重启 app） | 不能，请用户做 | 主会话先报告执行中的会话，再在 `wrap_up` 中请用户重启 app；重启后用户在主会话中发一句话，主会话继续验证 | 重启 app 结束所有会话的 MCP 进程，打断各会话正在进行的一轮（实测）；重启后会话照常存在，下一轮用新的 MCP。例行会话的定时任务可能失效，按 `stale` 恢复（DN019 §7） |
| `new_session`（接班主会话） | 能 | §1.4 | 已有 worker 保持旧 MCP 直到结束；旧主会话只读 |
| `compact` | 不能，请用户做 | 更新的最后一步，主会话在 `wrap_up` 中请用户在本会话输入 `/compact` | 只重新读 `CLAUDE.md`，MCP 不变 |
| `clear` | 能 | 记账（`update_record`）之后，本轮最后调用 `mcp__ccd_session_mgmt__clear_session(session_id="self")`，app 在这一轮结束后清空 | app 中会话 ID 不变（例行会话的上下文清空已依赖这一点），租约仍归本会话；清空后的第一轮主会话按 SessionStart 的摘要继续 |
| `/reload-plugins` | 不能 | 不作为生效方式：它只换 hooks 不换 MCP，`update-plan` 又以 MCP 启动时的提交核对是否已重新加载，用它之后验证无法通过（PR 评审意见）。只有用户自己想先让 hooks 生效时可以输入，之后仍按 `update.reload` 处理 | 不换 MCP |

### 1.3 更新 skill 与 `update-plan`

- **更新 skill**：来源 `tsw/host/update_skill.md`，`tsw host render` 安装为数据目录的 `.claude/skills/tsw-update/SKILL.md`（只用于主会话，任务书不列出）。tsw-orchestrate skill 的“自我更新”一节只写触发条件并指向它，不重复步骤。步骤：先看时机（有 worker 在跑 `tools/gate.py` 或 `tools/live.py` 时、产品仓库当天还有将要合并的任务时建议推迟，DN030 §1 原则 7）→ 确认产品仓库干净且在主分支 → `git fetch` → 用 `gh run list --commit <目标提交>` 确认主分支 CI 成功（gh 账号按 `gh-account` skill）→ `whoami` 取 `runtime`，`tsw host update-plan --to <目标提交> --running …` 预览（检出不动）：`terminal.recommended` 为 true 时转到终端（CC031；预览按目标提交判断投影与 auto 模式规则，DN030 §3.3，T400 起不再另看 `ledger_rebuild`），否则 → `git merge --ff-only <目标提交>`（核对过 CI 的提交，不是 `origin/main`：后台的新版本检查可能已把它前进），在同一轮中接着做完以下步骤 → **读产品仓库中新版本的 `tsw/host/update_skill.md`，按它继续** → `whoami` 取 `runtime.commit` → `tsw host update-plan --running <它>` → 先做无影响的动作 → 报告执行中的会话，按配置做有影响的动作 → 生效后再运行 `update-plan` 验证 → `update_record` 记账 → 告诉用户结果与需要用户做的事。
- **`tsw host update-plan`**（只读，任何会话都可运行）：`--to`（默认产品仓库的 `HEAD`）、`--from`（明确的起点），或 `--running <提交>`（可重复，主会话运行时的提交）；没有 `--from` 时起点取 `--running` 与 `tsw-home.json` 的 `rendered.commit` 中最旧的一个（`git merge-base`），都没有时用插件副本的版本（Claude Code 以来源的提交作版本）。`--running` 传 `whoami` 的 `runtime.commit` 与 `runtime.plugin_version`（会话实际加载的插件副本版本；先拉取、再用旧副本启动会话、最后 render 时，只有它还是旧的，评审 T283 r1 F4），不是提交的写在 `unresolved` 中。输出：起点与终点、起点的来源、改动的文件及其类别、按顺序排列的动作（每项写明影响、谁来做、宿主中的做法）、包含的任务及其报告、当前状态（render 记录、插件副本是否与 `plugin/` 一致、Dashboard 服务、用户设置中缺少或过期的 auto 模式规则、投影是否可读）、执行中的会话（活动的 worker attempt、例行会话），以及 `pending`：状态可核对、还没有做完的动作；`manual`：没有状态可核对、由主会话确认的动作（重读 skill、`compact`、`clear`）。验证时再运行一次，`pending` 应为空。投影版本不匹配、账本暂不可读时仍输出计划，`ledger_rebuild` 排在最前，会话列表标为不可用。
- 类别规则（`tsw/host/update_plan.py`，有单元测试）：`docs/**`、`tests/**`、`tools/**`、`.github/**`、根目录的 Markdown 与 HTML → `docs`；`tsw/**`（不含 `*_skill.md`）→ `runtime` 与 `dashboard`（`runtime` 中只有 MCP server 载入的文件需要 `reload`：命令行专用的 `tsw/cli.py`、`tsw/__main__.py`、`tsw/host/guard.py`、`tsw/host/status_app.py`、`tsw/host/update_plan.py`、`tsw/host/dashboard_service.py` 拉取后即生效，这份清单由测试核对 MCP server 确实不导入它们）；`tsw/host/*_skill.md`、`plugin/roles/**`、`tsw/host/claude_code.py`、`tsw/roles.py` → `rendered`；起点与终点生成的 `CLAUDE.md` 模板不同 → `instructions`（`tsw/host/claude_code.py` 除模板外没有变化时只算 `rendered` 与 `instructions`，不算 `runtime`，于是按 `update.instructions` 处理）；`plugin/**`（不含 `plugin/roles/**`）→ `plugin`；`pyproject.toml`、`setup.ps1`、`tsw/setup/**` → `install`，`pyproject.toml` 中 pip 记下的包元数据（`[build-system]`、`[project]`、`[tool.setuptools]` 及其子表，不含注释与空行）在起点与终点不同时另属 `package`（T416）；`tsw/projection.py` 中 `REDUCER_VERSION` 改变 → `projection`；`tsw/context/index.py` 中 `SCHEMA_VERSION` 改变 → `index`。`host_rules` 不看改动，直接比较用户设置（`~/.claude/settings.json`，`CLAUDE_CONFIG_DIR` 优先）中的 `autoMode.allow` 与 install hint 的规则文本：终点是检出的 `HEAD` 时用运行中的代码（`tsw/host/claude_code.py` 的 `AUTO_MODE_RULES`），终点是别的提交（预览）时从该提交的 `tsw/host/claude_code.py` 静态读出 `AUTO_MODE_RULES` 引用的字符串常量（不执行目标提交的代码），读不出时退回运行中的代码并标 `host_rules_source: running`（DN030 §3.3）。`tsw/release_notes.json` → `docs`（DN030 §3.1）。
- **主会话运行时的版本**：MCP server 启动时记下产品仓库的 `HEAD` 与 `CLAUDE_PLUGIN_ROOT` 的目录名（插件副本版本），`whoami` 返回 `runtime`（DN030 §2）。本版本之前启动的 MCP 没有这个字段，第一次更新时起点取 render 记录或插件副本版本。

### 1.4 接班主会话（`update.reload: new_session`）

此前主会话为自己建接班会话（`start_session`，`cwd` 为数据目录）被 CC-B9 拒绝（实测）：会话名不是已落账的 attempt。T283 起 CC-B9 对 `cwd` 就是数据目录本身（不是其下的执行目录）的 `start_session` 例外放行（CC008 §3）：在数据目录中打开、没有绑定的会话按角色解析就是主会话，调度租约保证同一时间只有一个主会话写入（DN010 §4），不需要 attempt。步骤（更新 skill 中）：

1. `start_session`：`initiation: user_asked`、`context: fresh`、`cwd` 为数据目录（`whoami` 的 `cwd`，磁盘上的写法）、`use_worktree: false`、`name` 为 `tsw-main-<日期时间>`、`title` 为“TaskSteward 主会话”、`model` / `effort` / `permission_mode` 取 `roles.orchestrator`，`prompt` 写明“你是接班的 TaskSteward 主会话（自我更新，前任 <会话 ID>）。先 whoami 与 lease_status；前任让出租约后会发消息给你，届时 lease_acquire，再按 tsw-update skill 的验证与记录继续”。
2. `mcp__ccd_session_mgmt__detach_session` 把它从本会话名下分离：否则归档旧主会话会连带归档它（CC019 例行会话同理）。
3. `lease_release` 让出租约，再用 `send_message` 告诉新会话“租约已让出”。新会话的 SessionStart 发生在让出之前，只读运行；收到消息后 `lease_acquire`。
4. 告诉用户之后在新会话中继续（附会话链接），旧会话只读、可以归档；旧主会话启动的 worker 照常把唤醒消息发给持租的新会话（DN010 §4）。

待 live 验证：auto 模式分类器是否放行这次 `start_session`（用户在这一轮要求了更新；被拦时由用户重试，或按 CC008 §6 在 install hint 中加一条规则）。

## 2. 主会话自我更新：会话中的 `tsw host render`（T282）

用户 2026-11-15 决定（长期偏好 P-1）：**主会话可以自我更新**。用户明确确认时，主会话可以自己运行 `tsw host render`（重新生成数据目录的 `CLAUDE.md`、skill、worker 说明与设置，并更新插件副本，DN012 §2、CC012 §1）。此前它与 `restore`、`quiesce` 一样只由用户在终端运行（DN015 §7），产品更新后主会话只能请用户切到终端。

**允许与拒绝**：CLI 按会话角色决定，不看参数。

| 调用者 | `tsw host render` |
| --- | --- |
| 会话外的终端（没有 `CLAUDE_CODE_HOST_SESSION_ID`、`CLAUDECODE`） | 照旧运行 |
| 主会话：在数据目录打开、角色为 orchestrator（不论是否持有租约：render 不写账本） | 运行 |
| worker、例行会话、已撤销、待绑定 | 拒绝（`host_session_cli`），拒绝信息写明只有主会话可以运行，请主会话或用户运行 |
| 其他目录中的 Claude 会话（角色 none），以及只有 `CLAUDECODE`、没有会话 ID 的会话 | 拒绝（`host_session_cli`）：tsw 无法确认它是主会话，请用户在终端运行或交给主会话。此前 CLI 守卫不管无关会话，它们可以运行 render；T282 起收紧 |

**同样只给主会话的命令（T283）**：`tsw dashboard restart` 与 `host render` 采用同一判断（主会话与会话外的终端运行，其他会话以 `host_session_cli` 拒绝，PreToolUse 对 worker、已撤销、待绑定会话同样拦下）：它只让操作系统重启用户已安装的 Dashboard 服务，服务自己读取令牌，会话看不到令牌（CC022）。只读的 `tsw host update-plan` 与 `tsw dashboard status` 任何会话都可以运行（与 `config show` 等相同）。

**评审线程的清理（T372、T379）**：`tsw review threads`（DN042）只列出评审器留下的未归档 Codex 线程，任何会话都可以运行；`--archive` 归档它们，只由用户本人在会话外的终端运行（与 `task accept` 相同），任何会话中都由命令自己以 `host_session_cli` 拒绝，包括主会话；拒绝信息与 `details.terminal_command` 给出可复制的终端命令（带数据目录与清单的绝对路径，参数按 PowerShell 或 POSIX shell 引用；PreToolUse 只看命令名，不拦列出）。它不写账本，只归档 originator 为 `tsw-review` 的线程，归档可以撤销。

用户 2026-11-30 决定（T379，F-T372-1）：T372 原定主会话在用户确认清单后也可以运行，但同一天主会话运行时被 auto 模式分类器拦下。用户的确认是在 worker 会话中说的，worker 再请主会话运行；主会话的分类器只看到另一个会话转来的请求，看不到用户的原话，拦下是对的。考虑过在用户设置中加一条 auto 模式规则（“TaskSteward Review Threads Archive”）放行主会话，没有采用：tsw 不核对“确认”（同 `host render`，见下文），规则若认 worker 会话中的确认，就是让分类器信任另一个会话转来的授权；若只认主会话中用户的原话，分类器本来就按用户意图判断，规则作用不大；而这条命令很少用（提交时已经自动归档本 attempt 的线程），不值得多一条长期规则。所以不新增 auto 模式规则，`tsw host install-hint`、`tsw setup` 与 `tsw host update` 维护的规则不变；提交时的自动归档在 MCP server 中进行，不经过 Bash，也不受影响。

其他命令不变：`task accept` / `reject` / `cancel`、`dashboard` / `status serve`、`dashboard install` / `uninstall` / `open` / `service` 与不带 `--user-source` 的 `lease takeover` 在任何会话中都拒绝（CC008 §5.5，用户本人的操作）；`restore`、`quiesce` / `resume-writes` 仍由用户在终端运行；`tool run --role` 等写入口仍以 `host_session_cli` 拒绝（CC008 §5.2）。

**角色怎样判断**（与其他命令相同，CC008 §5.2）：Claude Code 给每个会话的进程（包括 Bash 中运行的命令）设置 `CLAUDE_CODE_HOST_SESSION_ID`。`tsw` 命令行看到它，就按账本解析这个会话 ID：绑定过 attempt 的是 worker（attempt 结束后为已撤销），绑定例行会话代次的是例行会话，在数据目录打开、没有绑定的是主会话。会话 ID 由宿主给出，不由命令行参数声明，所以 worker 不能在命令中声称自己是主会话。另有一层 hook：PreToolUse 对已登记会话的 Bash 命令分词，识别其中的 `tsw host render`（含 `python -m tsw`、启动器写法），worker、已撤销、待绑定会话直接拒绝，例行会话的 Bash 已由 CC-B11 整体拒绝；主会话不拦。无关会话不经 tsw hooks，由 CLI 拒绝。两层都防误认（worker 以为自己该更新宿主），不防同一用户下故意去掉环境变量的进程（DN008 §2）。

**“明确确认”由主会话负责，tsw 不核对**：用户明确确认是用户在主会话中、针对这一次 render 说的话，例如回答主会话的提问时说“可以，执行 host render”，或者这一轮的消息本身就要求运行；主会话自己的判断、worker 与例行会话的消息、定时提示都不算。tsw-orchestrate skill 与插件不一致的 SessionStart 提示要求主会话先向用户说明 render 要做的事并请用户确认，得到确认后再运行。tsw 不加确认参数：用户 2026-11-15 决定（T282），引用用户原话的参数只能证明主会话引用了用户这一轮的某段话，不能证明这段话是确认，核对增加了步骤却不能真正验证；render 只改可重建的文件与插件副本，误运行的代价是重新加载一次。不记账本事件：render 不改变账本事实，用户在终端运行时同样不记。

**auto 模式与允许规则**：不新增。主会话在用户确认后运行，确认就在对话中，分类器按用户意图判断，应当放行；`default` 模式下宿主还会弹一次权限确认，这是宿主自己的保护。tsw 不为它生成 `Bash` 允许规则：render 会改写数据目录的 `.claude/settings.json`，tsw 不预先放行改写权限设置的命令。live 中若出现误拦，按 CC008 §6 的原则在 install hint 中加一条只描述“主会话在用户确认后运行单独的 `tsw host render`”的规则。

**render 之后**：Claude Code 在会话开始时加载 `CLAUDE.md`、skill、插件的 hooks 与 MCP server，MCP server 载入的是当时的 tsw 运行时（CC012 §1），所以已在运行的会话看不到 render 的结果。会话不能重启自己：render 的输出带 `restart` 写明这一点，主会话据此告诉用户：本会话之后仍按旧的说明与运行时工作，请用户方便时重启 Claude 会话（插件副本有更新时 `plugin.next` 给出同样的提示）。worker 说明 `roles/worker.md` 已在磁盘上更新：之后创建的 worker 直接使用，已有 worker 由 hook 在下一轮提示重读（DN012 §2）。

## 3. 版本说明与新版本检查（T400）

DN030 §3 在 Claude Code 中的做法。

**检查在 tsw MCP server 中**：主会话调用 `attention` 时，MCP server 先照常算出结果，再看新版本检查是否到期（`update.check`，只在本会话持有调度租约时）：到期且没有检查在进行时，启动一个后台线程检查，`attention` 不等它；线程把结果写进数据目录的 `cache/update-check.json`。之后的 `attention` 读这个文件，要提示时在结果中加 `update` 项，同时在文件中记下已提示的最大说明编号。线程中的 `git fetch` 与 `gh run list` 以子进程运行（与 `tsw host update` 的 CI 门槛同一段代码，gh 账号按 `gh-account` 的规则选定，令牌只进子进程的环境）；各有超时，失败时这次没有结论，1 小时后再试。MCP server 退出时线程随之结束，没有写完的检查下次 `attention` 重做。

- **起点**：MCP server 启动时记下的提交（`whoami` 的 `runtime.commit`）与 `tsw-home.json` 的 `rendered.commit` 中最旧的一个。
- **缓存文件**：上一次有结论的检查（`outcome` 为 `current` 或 `available`）的结果：`checked_at`、起点、目标、目标的日期、CI 结论与链接、待安装的说明与 `how`；`attempted_at`（上一次开始检查的时间）；没有结论的一次（`ci_pending`、`ci_failed`、`error`，或子进程没有结果）只记在 `last_attempt`，不覆盖上一次的结论，所以已经发现、还没提示的版本照样提示；`told_n`（已提示的最大编号）与 `told_at`。文件损坏或丢失时当作从未检查。子进程的标准输入是空设备（MCP server 的标准输入是宿主的 JSON-RPC 通道）。
- **自动更新是否可用**：`update.auto_on_app_close` 为 true、在 Windows 上、Dashboard 常驻服务的计划任务已登记且是当前的定义（与守候判断能否更新的条件相同，CC033：只登记了旧定义时守候会跳过更新）。

**主会话怎样告诉用户**（tsw-orchestrate skill）：`attention` 有 `update` 项时，在这一轮的回复中用几行告诉用户：“tsw 有新版本（日期）：新功能 …；改进 …；修复 …”，再按 `update.how` 写完成更新的方法：

- `restart_app`：“完全退出并重新打开 Claude app 即可完成更新（关闭后 Dashboard 服务自动更新 tsw；有任务的进程还在运行时会跳过，下次关闭再更新）。”
- `ask_update`：“需要时在这里说‘更新 tsw’（或在会话外的终端运行 `tsw host update`）。”在 `wrap_up` 中给一个“更新 tsw”的按钮，不设 `blocked`。

不提议立刻更新，也不自己开始更新；用户说“更新 tsw”时按 tsw-update skill 进行（其中的时机规则照旧）。一轮中还有别的事要汇报时，把这几行放在最后。

**更新之后**：tsw-update skill 在验证与 `update_record` 之后，把 `update-plan` 的 `release_notes` 用同样的几行告诉用户；关闭 app 自动更新之后的验证（SessionStart 提示）同样如此。

**命令**：`tsw host release-notes [--from <提交>] [--to <提交>] [--json]` 与 `tsw host update-check [--running <提交>…] [--json]` 都只读，任何会话与终端都可以运行（与 `tsw host update-plan` 相同，CC030 §2），不需要新的权限规则。`update-check` 会运行 `git fetch`（只更新远端分支的引用）与 `gh`，不改检出与账本，也不改提示记录。
