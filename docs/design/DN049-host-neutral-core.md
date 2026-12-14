# DN049 宿主无关的核心：接入第二个宿主之前的核心改造

- 状态：已确认（T404，M-T404-11）；第 2 步核心改造已实现（T405，§7），第 3 步 Copilot 宿主插件（T406）；第 3 步发现的核心改动（T423，§8）
- 日期：2026-12-04
- 相关：[DN006 插件层](DN006-plugin-layer.md) · [DN012 宿主集成](DN012-host-integration.md) · [DN013 会话适配器](DN013-session-adapters.md) · [DN008 校验原则](DN008-guardrails.md) · [DN015 存储后端与数据目录](DN015-storage-and-data-directory.md) · Copilot 宿主：[CP001](copilot/CP001-sessions-and-hooks.md) · Claude Code 宿主：[CC012](claude-code/CC012-host-integration-and-hooks.md)

## 1. 背景与目标

用户 2026-12-03（M-T403-5）在 T403 报告之后要求接入 GitHub Copilot app 作宿主，分三步：“1. 撰写设计稿，设计需要增加的功能和ghcp host plugin 2. 对项目核心增加功能以适配claude code and ghcp的需求，保持现在CC host功能不变。 3. 实现ghcp的host plugin，只改动plugin。”本文是第 1 步中核心的部分；Copilot 宿主插件的设计在 `docs/design/copilot/`（[CP001](copilot/CP001-sessions-and-hooks.md) 起）。

DN006 设计了插件层，但代码中只有能力声明表（`tsw/plugins/catalog.py`），没有 `HostIntegration` / `SessionAdapter` 的实现；Claude Code 宿主的做法分散在核心与共用文件里（T403 报告 §9.4）。所以第 3 步“只改插件”的前提是第 2 步先把这些宿主相关的部分移到接口后面。本文列出第 2 步要增加的每一项功能：做法、要改的文件、怎样保证 Claude Code 宿主的行为不变，并划定第 2 步与第 3 步的分界（§5）。

目标：

1. 第 2 步之后，接入 Copilot（或其他宿主）只需要新增插件目录中的文件（§5.1），不再改核心。
2. Claude Code 宿主的行为不变：渲染出的文件与改动前逐字节相同，hook 对同一输入给出相同输出，Claude 的全部测试层级与 live 场景通过（§4）。
3. 对外契约只增不删（[compatibility.md](../development/compatibility.md)）：账本事件、配置键、MCP 工具、CLI 命令与输出只增加。

非目标：同一个数据目录同时服务两个宿主（T403 X10：一个数据目录只有一个主宿主，`plugins.host_integration` 只有一个取值）；Copilot 宿主的具体做法（在 CP 文档中）。

## 2. 第 2 步的边界原则

- **核心不按宿主名分支**（DN006 §5.2）：核心只读能力声明与宿主插件提供的函数。代码中出现 `"claude-code"`、`"copilot"` 字样的判断只允许在插件注册表与插件目录里。
- **先搬家、后改造**：Claude 宿主的现有实现先原样搬到接口后面（文件移动与包装，不改逻辑），再在核心中增加 Copilot 需要的能力。两类改动分开提交，评审时移动的提交用 `git diff -M` 核对为纯移动。
- **Claude 的默认值即现状**：每个新能力在 Claude 上的取值让核心走原来的路径（例如 `host_worktree=false` 时 `attempt_start` 照旧建 worktree）。

## 3. 核心要增加的功能

### 3.1 宿主集成与会话适配器接口写进代码

**做法**：把 DN012 §2 的 `HostIntegration` 与 DN013 §2 的 `SessionAdapter` 写成 `typing.Protocol`，加上本文新增的几项（§3.2–§3.6），由插件注册表按配置加载：

```python
class HostIntegration(Protocol):
    name: str
    def capabilities(self) -> HostCaps: ...
    def render_instructions(self, home: Home, config: EffectiveConfig) -> list[GeneratedFile]: ...
    def render_tools(self, home: Home) -> list[GeneratedFile]: ...
    def render_guards(self, home: Home) -> list[GeneratedFile]: ...
    def text_slots(self) -> Mapping[str, str]: ...                 # §3.5 说明中的宿主段落
    def vocabulary(self) -> HostVocabulary: ...                    # §3.6 工具名与宿主文字
    def hook_codec(self) -> HookCodec: ...                         # §3.4 hook 输入解析与输出格式
    def call_identity(self, env: Mapping[str, str], meta: object) -> CallIdentity | None: ...  # §3.3
    def install_hint(self, home: Home) -> str: ...
    def install_plugin(self, checkout: Path) -> PluginReport: ...
    def apply_user_settings(self, home: Path, rules: list[str], backup: Path) -> SettingsReport: ...
    def remove(self, record: InstallRecord) -> RemoveReport: ...
    def update_plugin(self) -> PluginReport: ...
```

`SessionAdapter` 在 tsw 一侧只有能力声明与 direct 方式的动作；delegated 方式的动作由主会话照 skill 用宿主工具执行（DN006 §4），适配器提供的是 skill 中的宿主段落（§3.5）与回执的校验（例如会话 ID 的格式、`get_session` 回执中路径与分支的字段）。

**注册**：`tsw/plugins/registry.py` 列出本版本带的插件实现，每个插件是 `tsw/hosts/<宿主>/` 下的一个包，导出 `register()`，返回它提供的宿主集成与会话适配器（DN006 §5.1 的 `provides`）。`catalog.py` 的 `SESSIONS`、`HOST_INTEGRATIONS`、`PERMISSION_NAMES` 改为从注册表汇总，配置校验（DN003 §4）不变地读这些表。

**Claude 搬到第一个实现后面**：`tsw/host/claude_code.py`、`claude_install.py`、`plugin_copy.py`、`transcript.py` 与 `catalog.py` 中 `claude-app`、`claude-headless` 的声明移到 `tsw/hosts/claude_code/`；`tsw host render`、`tsw setup`、`tsw host update` 经注册表调用它。评审器（`codex-app-server`、`codex-exec`、`copilot-cli`）的声明与实现留在原处，只经注册表登记（它们是 direct 的一次性会话，不属于某个主宿主）。

| 文件 | 改动 |
| --- | --- |
| `tsw/plugins/api.py`（新） | `HostIntegration`、`SessionAdapter`、`HostCaps`、`HookCodec`、`HostVocabulary`、`CallIdentity` |
| `tsw/plugins/registry.py`（新） | 插件列表、按 `plugins.host_integration` 与 `plugins.sessions` 取实现 |
| `tsw/plugins/catalog.py` | 表改为从注册表汇总；`SessionCaps` 增加 §3.2 的字段 |
| `tsw/hosts/claude_code/`（新，自 `tsw/host/` 移入） | Claude 的宿主集成与 `claude-app`、`claude-headless` |
| `tsw/host/render.py`（自 `claude_code.py` 拆出的宿主无关部分）、`tsw/cli.py`、`tsw/setup/` | 经注册表调用 |
| `tsw/config.py` | `plugins.host_integration` 的合法取值来自注册表（§3.7） |

**Claude 不变**：搬家提交只移动与包装；`tsw host render` 在固定的数据目录夹具上生成的全部文件、`tsw setup plan` 的输出与改动前逐字节相同（§4）。

### 3.2 宿主建的 worktree 的接管与登记

Copilot app 的 `create_session` 没有目录参数，只能在已登记的项目中启动会话；仓库项目用 `workspace_type: "worktree"` 时由 App 新建 worktree 并在其中启动（[CP010 §2](copilot/CP010-sessions.md)）。tsw 不再自己建 worktree，而是登记 App 建的那个。

**能力声明**（`SessionCaps` 增加，Claude 的取值即现状）：

| 字段 | 含义 | `claude-app` | `copilot-app` |
| --- | --- | --- | --- |
| `open_existing_dir` | 能在 tsw 指定的已有目录中启动会话（已有字段，此前没有代码读取） | 是 | 否 |
| `host_worktree` | 宿主为会话新建 worktree，并能读回路径与分支 | 否 | 是 |
| `close_deletes_dir` | 归档或关闭会话时宿主删除它的 worktree | 否 | 是 |
| `move_into_dir` | 会话能自己移到另一个目录（备用会话池的前提，DN038） | 是 | 否 |

**流程**（`open_existing_dir=false` 且 `host_worktree=true` 的 worker 适配器）：

1. `attempt_start` 照旧建执行目录 `work/<任务>/<attempt>/`（报告草稿、评审材料、产出都在这里），但不为主仓库建 worktree；结果的 `create` 中带宿主建 worktree 需要的中性参数：仓库 id、基线（仓库现有的 `repositories.<id>.base_ref` 与 `remote`，`tsw/workspace.py` 已按它们取基线；接手时为上一个 attempt 的分支，见第 4 条），由宿主集成映射为宿主的基线参数（Copilot 的 `base_branch`）、会话名、prompt。附加仓库（DN039）照旧由 tsw 在执行目录下建 worktree，worker 按绝对路径工作（它们本来就不是会话目录）。
2. 主会话用宿主工具创建会话，再读回会话的路径与分支，在回执（`attempt_reconcile` / `operation_receipt`）中交回 `worktree: {path, branch}`。
3. tsw 校验后记新事件 `attempt.worktree_adopted`（`task_id`、`attempt`、`repo`、`path`、`branch`、`head`、`source: host`）：路径是配置的仓库检出的 worktree（`git rev-parse --git-common-dir` 相同）、顶层就是该路径、在该分支上、不在数据目录的其他执行目录中、没有被其他未结束的 attempt 登记。校验不过时拒绝回执并说明，会话保留，由主会话按 DN002 §5.3 处理。
4. 新 attempt 接手上一个 attempt（DN002 §5.4）：宿主不能在已有 worktree 中开新会话，所以新会话以上一个 attempt 的分支为基线新建 worktree（Copilot 的 `base_branch` 是否接受本地分支待实测，CP001 §4 V2；不接受时 worker 开工第一步在自己的 worktree 中把分支重置到上一个 attempt 的提交，本地分支在同一仓库的所有 worktree 间共享，不需要推送；`attempt_start` 在任务书中给出这个提交）。上一个 worktree 中未提交的改动不会带过去：`attempt_start` 检查它，有未提交改动时在结果中列出并拒绝，主会话请用户决定（提交成 WIP、放弃或手工处理），不自动处理。
5. 基线与分支名：宿主可能以远程默认分支为基线（Copilot 实测用 `origin/<默认分支>`），所以 `host_worktree=true` 时 `repositories.<id>.base_ref` 必须是远程分支（配置校验检查，没有配置时取远程默认分支，与宿主一致），本地未推送的提交不会进入 worktree。宿主或会话可能在开始后改分支名（Copilot 实测会提示子会话 `rename_branch`）：账本记录 worktree 的路径，分支名只是登记时的信息，需要分支时（评审范围、提交、护栏）从 worktree 读当前分支。
6. 不涉及仓库的任务与例行会话：`open_existing_dir=false` 时会话只能在宿主登记的项目中启动，这类会话的目录是数据目录本身（Copilot 的文件夹项目）。可写路径仍只是执行目录；会话目录一致性检查把“会话目录就是数据目录”视为一致（只对这类适配器）。
7. 归档顺序（`close_deletes_dir=true`）：会话归档会删除它的 worktree，所以 tsw 在 `session_check`（DN037）与归档提示中只在任务已验收、取消或归档，且分支已合并或已推送、没有未提交改动时才给出归档；否则列为“暂不归档”并写明原因。tsw 自己从不删除或移动登记的 worktree。

**读到 worktree 的地方**改为“登记的 worktree 优先，没有登记时用 `<执行目录>/<仓库 id>`”（Claude 永远走后者）：

| 文件 | 改动 |
| --- | --- |
| `tsw/events.py`、`tsw/machine/reducers.py`、`tsw/projection.py`、`tsw/machine/schemas.py` | 新事件 `attempt.worktree_adopted`；投影 `attempts` 增加 `worktree_path`、`worktree_branch`（只增，可重建）；回执 schema 增加可选的 `worktree` |
| `tsw/workspace.py` | `plan` 按 `host_worktree` 不建主仓库 worktree，返回基线分支；新增 `adopt()` 做第 3 步的校验；接手检查第 4 步 |
| `tsw/machine/orchestrator.py` | `attempt_start` 的 `create` 中带中性参数；回执处理调用 `adopt()` |
| `tsw/host/identity.py` | worker 的可写路径、会话目录一致性（`cwd_consistent`）与绑定前的 `listing_identity` 都认登记的 worktree |
| `tsw/review/run.py` | 评审的 worktree 与提交范围从登记的路径取 |
| `tsw/machine/worker.py`（提交与 `worktree_clean` 核对）、`tsw/host/guard.py` 中按 worktree 判断的规则（CC-B3–CC-B7） | 同上 |
| `tsw/machine/session_titles.py`（DN037 的 `session_check`） | 第 7 条的归档顺序 |
| `tsw/home.py` | 隔离数据目录的查找（`claiming_home`，决定 0003）：会话目录向上找不到数据目录时，再看该 worktree 私有 git 目录中的 `tsw-claim` 文件（`<git-dir>/tsw-claim`，内容为数据目录的路径，只在该数据目录声明了 `claim_sessions` 且账本登记了这个 worktree 时有效）；`adopt()` 写这个文件。它在 worktree 的私有 git 目录里，不进工作区、不会被提交 |

**Claude 不变**：`claude-app` 的 `host_worktree=false`，以上每处都走原路径；`tsw-claim` 只在 `adopt()` 时写，Claude 的 worktree 在数据目录之下，向上查找先命中。component 测试对 Claude 的 `attempt_start`、评审、提交保留原有用例不改；新路径另加用例（假宿主建的 worktree）。

### 3.3 按每次调用的 `_meta` 取身份

现在 hooks 与 MCP 都从进程环境读会话 ID（`CLAUDE_CODE_HOST_SESSION_ID`）。Copilot app 中这不总成立：阶段 0 实测（[CP001 §3.2](copilot/CP001-sessions-and-hooks.md) 第 3 项）每个会话有自己的 MCP 进程、环境中的 `COPILOT_AGENT_SESSION_ID` 正确，`preMcpToolCall` hook 还能把会话 ID 注入每次调用的 `_meta`；但 hook 进程环境中的会话 ID 不对，只能用 hook 输入中的 `sessionId`（T403 担心的“进程池共用 MCP 进程”没有出现）。所以身份的来源要由宿主决定。T369 为 Codex 留下的机制（`TSW_HOST` 加 `_meta`，`tsw/host/identity.py` 的 `session_from_meta`）改为由宿主插件提供：

- `HostIntegration.call_identity(env, meta)` 返回本次调用的会话 ID 与会话目录（`CallIdentity`），或 `None`（照旧读环境）。核心不知道 `_meta` 里的键名：Codex 的 `threadId`、Copilot 的注入键都在插件里。`TSW_HOST` 的取值选择用哪个插件的解析；没有 `TSW_HOST` 时只读 `CLAUDE_CODE_HOST_SESSION_ID`，与现在相同。
- `tools/list` 在第一次调用之前发生，照旧按会话目录与环境猜身份（`listing_identity`）；Copilot 的 MCP 进程环境中有正确的会话 ID，可以直接解析。会话目录可能在数据目录之外（App 建的 worktree），`listing_identity` 按登记的 worktree 匹配（§3.2）。
- hooks 的身份按每次 hook 输入中的会话 ID 解析（§3.4 的 `HookCodec` 给出）；`HookCodec` 不给出时（Claude）照旧读 hook 进程的环境。
- **登记之前的身份**：`open_existing_dir=false` 的宿主上，新会话的第一轮可能在主会话交回回执之前就开始；这时账本中还没有它的会话 ID，会话目录要么是还没登记的 App worktree，要么是数据目录本身（不涉及仓库的 worker、例行会话），现有的 `resolve` 会把后者认成主会话（`tsw/host/identity.py` 中“会话目录就是数据目录 → orchestrator”）。所以不能依赖登记的路径：`attempt_start` 与 `routine_start` 生成的 prompt 带一个一次性的绑定标记（与 `start_requested` 事件一起落账，不是秘密，只用于关联），会话的第一个动作是带着它调用 `whoami(binding=…)`（新增的可选参数）；宿主的 `sessionStart` hook 能拿到首条提示时（Copilot 的 `initialPrompt`）也按它关联。关联后该会话 ID 记为对应 attempt 或例行代次的待绑定会话（与 Claude 的待绑定相同，只开放 `whoami`、hooks 拒绝写入），主会话的回执再完成登记。带标记、尚未关联完成的会话在数据目录中也不认成主会话；没有标记的会话照旧按现有规则解析。Claude 的 prompt 不带标记（`open_existing_dir=true` 时不生成），行为不变。

| 文件 | 改动 |
| --- | --- |
| `tsw/host/identity.py` | `session_from_meta` 改为调用宿主插件；`META_HOSTS` 来自注册表；`resolve` 接受 codec 或插件给出的会话 ID；按绑定标记关联的待绑定会话先于“数据目录 → 主会话”判断 |
| `tsw/machine/orchestrator.py`、`routine.py`、`schemas.py`、`events.py` | `open_existing_dir=false` 时 prompt 带绑定标记并随 `start_requested` 落账；`whoami` 增加可选参数 `binding`；关联记新事件 `attempt.session_seen`（只增） |
| `tsw/host/mcp.py` | `tools/call` 的身份按上面；`_meta` 原样交给插件 |
| `tsw/hosts/codex/`（只有身份解析，T371 撤回后留下的部分） | `threadId` 的解析从 `identity.py` 移入 |

**Claude 不变**：Claude 的 MCP 注册不带 `TSW_HOST`，走原路径；surface 测试中 MCP 与 hooks 的录制样本输出不变。

### 3.4 护栏规则与宿主工具名、hook 输入格式分离

`tsw/host/guard.py`（约 1700 行）同时做三件事：解析 Claude 的 hook 输入（`tool_name`、`tool_input`、`Bash` / `Edit` / `Write` / `MultiEdit` / `NotebookEdit`、`mcp__ccd_session__start_session`）、判断规则（CC008 的 block list）、按 Claude 的格式输出（`hookSpecificOutput`、退出码）。拆成：

- **中性动作**（核心）：`WriteFile(paths)`、`RunCommand(command, shell)`、`ReadFile(paths)`、`StartSession(name, cwd)`、`McpCall(server, tool, args)`、`ScheduleTimer(prompt)`、`Other(tool)`；规则只对中性动作判断，结果为 `allow` / `deny(reason)` / `context(text)`。
- **`HookCodec`**（插件）：把宿主的 hook 事件名与输入解析成中性事件与动作（Copilot 的 `toolName` / `toolArgs`、`powershell`、`apply_patch` 的补丁中的路径），把结果写成宿主要求的输出与退出码。
- **出错一律放行**（DN008 §8 第 2 条）：核心的入口捕获规则与解析中的所有异常，交给 codec 输出该宿主的“放行”。Copilot 的 `preToolUse` 出错是 fail-closed（hook 异常会拦下工具，[CP008 §2](copilot/CP008-guardrails.md)），所以“兜底放行”必须在核心入口，不能依赖宿主；启动器找不到 Python 时同样静默放行。

| 文件 | 改动 |
| --- | --- |
| `tsw/guard/rules.py`、`tsw/guard/actions.py`（新，自 `guard.py` 拆出） | 中性动作与规则 |
| `tsw/hosts/claude_code/hooks.py`（自 `guard.py` 拆出） | Claude 的 `HookCodec`：现有的解析与输出 |
| `tsw/host/guard.py` | 只剩入口：选 codec、解析身份（§3.3）、调规则、兜底 |
| `tsw/cli.py`（`guard` 子命令） | 增加 `--host`（缺省 `claude-code`）；事件名不再写死为 Claude 的五个（`choices`），由该宿主的 `HookCodec` 校验；数据目录不存在（没有 `tsw-home.json`）等提前返回的路径也按宿主输出“放行”（Claude 为空输出，Copilot 为 `{}`） |
| `plugin/bin/tsw_launch.py` | 找不到 tsw 运行时（`ImportError`）时按命令行的 `--host` 输出该宿主的“放行”并退出 0；没有 `--host` 时与现在相同（静默退出 0） |
| `plugin/hooks/hooks.json` | 不变（命令仍是 `tsw_launch.py guard <事件>`，不带 `--host`，即 Claude） |

**Claude 不变**：把 surface 测试中全部录制的 Claude hook 样本（`tests/fixtures/claude/`）与 component 测试中的护栏用例在拆分前后各跑一次，逐条比较输出字节与退出码；任何差异都算回归。

### 3.5 worker 说明与主会话 skill 按宿主渲染

只有少数段落依赖宿主（建会话、发消息、结束一轮的提问框、定时、报告链接）。T371 曾在来源文件中写各宿主的块（CX012 §1.2），这样第 3 步要改共用的来源文件。本设计改为**命名槽位**：

```text
<!-- slot: wrap-up-question -->
……Claude 的写法（wrap_up 的 ask、actions、blocked）……
<!-- /slot -->
```

- 来源文件（`plugin/roles/worker.md`、`tsw/host/*_skill.md`、`CLAUDE.md` 的来源）中依赖宿主的段落用槽位包起来，槽位里原样保留 Claude 的文字；渲染时去掉标记，Claude 的输出与现在逐字节相同。
- 宿主插件用 `text_slots()` 为每个槽位给出自己的文字，也可以整份替换一个文件（例如 Copilot 不用的 `update_skill.md`）。**另一个宿主必须为每个槽位给出文字**，缺一个时 render 失败并列出缺的槽位，不会把 Claude 的写法漏进别的宿主。
- 第 2 步只加槽位、不改文字；第 3 步只在插件中写槽位内容。第 3 步发现需要新槽位，属于核心改动（§5.2）。
- worker 说明：`tsw host render` 按数据目录的宿主渲染出 `roles/worker.md`；`attempt_start` 的副本一致性检查（DN012 §2）比较的是“来源按当前宿主渲染后的结果”与副本。
- 文件名与位置（`CLAUDE.md` / `.claude/skills/` 对 Copilot 的 `AGENTS.md`、`.github/` 等）由宿主集成的 `render_instructions` 决定，属于插件。

| 文件 | 改动 |
| --- | --- |
| `tsw/host/render.py`（新的宿主无关部分） | 槽位的解析、替换、缺失检查；worker 说明的展开 |
| `plugin/roles/worker.md`、`tsw/host/orchestrate_skill.md`、`handle_input_skill.md`、`task_intake_skill.md`、`teams_chat_skill.md`、`demo_skill.md`、`update_skill.md`、`gh_account_skill.md`、`tsw/hosts/claude_code/`（`CLAUDE.md` 来源） | 依赖宿主的段落加槽位，文字不变 |
| `tsw/machine/orchestrator.py`（`attempt_start` 的副本检查） | 比较渲染后的内容 |

**Claude 不变**：渲染逐字节比对（§4 第 1 条）。

### 3.6 `machine/` 中写死的宿主文字移到宿主层

核心生成给模型看的文字里写死了 Claude 的工具名：例行会话的指令与转发（`tsw/machine/routine.py`：`mcp__ccd_session_mgmt__send_message`、`archive_session`）、备用会话（`tsw/machine/spares.py`：`set_session_title`、`change_directory`、`start_session`）、chat 监视（`tsw/machine/chat_watch.py`）、工具描述（`tsw/machine/schemas.py`：`start_session`、`wrap_up`、`CronCreate`）、`tsw/host/mcp.py` 中的提示、`tsw/direct.py` 的宿主会话标记（`CLAUDE_CODE_HOST_SESSION_ID`、`CLAUDECODE`）、`tsw/host/transcript.py`（读 Claude 的 transcript 判断一轮的来源，CC018 §1）。

- 宿主插件提供 `HostVocabulary`：中性动作到宿主工具名与短语的映射（`send_message`、`archive_session`、`set_title`、`start_session`、`ask_box`、`timer` 等），以及 `session_markers`（`direct.py` 判断“在宿主会话中”用）与 `turn_origin(...)`（一轮开始的消息来源，CC018 §1 的做法移入 Claude 插件）。
- 核心的文字改为模板加词表；Claude 的词表给出现在的原文。
- 宿主不支持的能力在核心中按能力关掉，不靠文字：`move_into_dir=false` 时不建备用会话池（DN038），`timer=false` 时例行会话按 DN006 §7 降级。

| 文件 | 改动 |
| --- | --- |
| `tsw/machine/routine.py`、`spares.py`、`chat_watch.py`、`schemas.py`、`orchestrator.py`，`tsw/host/mcp.py`、`tsw/direct.py` | 文字取自词表 |
| `tsw/host/transcript.py` | 移到 `tsw/hosts/claude_code/`，核心经 `turn_origin` 调用 |

**Claude 不变**：单元测试对这些文字做快照（改动前生成、提交为夹具），改动后逐字节比较；MCP `tools/list` 的描述同样比较。

### 3.7 配置 `plugins.host_integration: copilot`

- `plugins.host_integration` 的合法取值来自注册表（§3.1）：第 3 步注册 Copilot 插件后，`copilot` 自然成为合法取值，`tsw/config.py` 不再改。默认值仍是 `claude-code`。
- 新增的校验（DN003 §4，按能力，不按宿主名）：`roles.worker.session` 为 delegated 时与主会话同一宿主（已有）；`host_worktree=true` 的 worker 适配器使用仓库前要在宿主中登记为项目，记在新键 `repositories.<id>.host_project`（宿主的项目标识；主会话登记后用 `config_change` 写入，CP010 §1），派发时没有这个键则 `attempt_start` 拒绝并提示先登记；`move_into_dir=false` 时 `spares.count` 必须为 0；`prestart=false` 时不做预启动（已有）。
- 一个数据目录只有一个主宿主（T403 X10）：`tsw init` 增加 `--host`（默认 `claude-code`），之后切换宿主按 DN030 的方式重新 render，不同时保留两个宿主的生成文件。

| 文件 | 改动 |
| --- | --- |
| `tsw/config.py`、DN003 §3–§4 | 取值来源、新键、新校验 |
| `tsw/cli.py`（`init`） | `--host` |

**Claude 不变**：默认配置与现有键的含义不变；`config validate` 对现有配置给出相同结果（单元测试）。

### 3.8 测试按宿主拆分（F-T371-1）

- 目录：宿主专属的测试放在 `tests/<层级>/hosts/<宿主>/`，夹具放在 `tests/fixtures/<宿主>/`（已有 `claude/`、`copilot/`）；与宿主无关的测试留在原处。第 2 步把只测 Claude 宿主的测试移到 `tests/<层级>/hosts/claude_code/`（纯移动），并为核心新增的能力写宿主无关的测试（用假宿主插件，放在 `tests/fixtures/fake_host/`）。
- 门禁：`tools/gate.py` 增加 `--host <宿主>`（默认全部）：只跑核心测试加该宿主的目录；CI 照旧跑全部。
- 一致性套件（`conformance`）按注册表中的每个会话适配器参数化：新插件注册后自动纳入。
- live：场景定义带 `host` 字段，`tools/live.py` 按宿主加载驱动（`tools/live/hosts/<宿主>.py`）；现有场景是 `claude-code`，名称与命令不变。Copilot 的场景由第 3 步新增。

| 文件 | 改动 |
| --- | --- |
| `tests/**` | 移动 Claude 专属测试；新增假宿主插件与核心能力的测试 |
| `tools/gate.py`、`tools/live.py`、`tools/live/scenarios/*.json` | `--host`、按宿主加载驱动 |
| `docs/development/testing-layers.md`、`ci.md` | 写明目录与 `--host`（规则文档，合并须用户确认） |

**Claude 不变**：移动前后的测试数量与名称一致（gate 结果文件中的用例清单比较），没有改动断言。

### 3.9 其他宿主耦合点

评审（T404 第 1 轮）与逐文件检索（`tsw/` 中提到 Claude 的文件）找到的其余耦合点。做法相同：核心经注册表调用宿主插件，Claude 插件给出现在的行为，宿主没有对应能力时按能力关掉该功能。

| 耦合点 | 文件 | 移到哪里 | 宿主没有对应能力时 |
| --- | --- | --- | --- |
| Dashboard 与 workdeck 中的会话链接（`claude://claude.ai/epitaxy/<会话>`） | `tsw/host/status.py`（`SESSION_URLS`、`DEFAULT_ADAPTER`）、`tsw/host/new_task.py`、`tsw/host/accept_dialog.py`（`session_href("claude-app", …)`） | `SessionAdapter.session_href(ref)`；默认适配器取 `roles.orchestrator.session` | 不给链接，只显示会话 ID |
| Dashboard 把消息投递到运行中的会话（DN025 回答问题、DN026 新建任务），与按宿主的会话登记判断会话是否还在（DN038） | `tsw/host/session_inbox.py`（`~/.claude/sessions`）、`tsw/host/inbox.py` | `HostIntegration.deliver_to_session(...)` 与 `session_alive(...)`，能力 `HostCaps.dashboard_delivery` | Dashboard 的回答与新建任务写进主会话的 inbox（DN026 已有的路径），由主会话下一轮处理；不判断进程是否还在 |
| 自我更新与更新计划：render、插件副本比较、用户设置中的规则（DN030、DN031） | `tsw/host/self_update.py`、`tsw/host/update_plan.py`（`CLAUDE_CODE`、`.claude/skills/`、`~/.claude/settings.json`、`AUTO_MODE_RULES`） | `HostIntegration` 的 `render_*`、`update_plugin`、`installed_copies()`、`render_sources()`（哪些源文件变化需要重新 render）、`apply_user_settings` | 无（每个宿主都要实现） |
| 关闭宿主应用时自动更新（DN033） | `tsw/host/auto_update.py`（`APP_IMAGE = "claude.exe"` 与提示语）、`tsw/host/processes.py` | `HostIntegration.app_process()`（宿主应用的进程名与提示语），能力 `HostCaps.update_on_app_close` | 关掉该功能（`auto_on_app_close` 不可开启，配置校验说明原因） |
| 安装、修复、卸载的宿主步骤（DN009） | `tsw/setup/steps.py`、`questions.py`、`interactive.py`、`record.py` | `HostIntegration.install_plugin`、`apply_user_settings`、`remove` 与 `setup_steps()`（宿主的前提检查与提问） | 无（每个宿主都要实现） |
| 投递的确认与重投：宿主接受消息不等于 worker 收到（Copilot 实测 App 重启会丢失已接受、待送达的消息，CP001 §3.2 第 6 项），而 `sync` 现在没有重投（`tsw/machine/runner.py` 的 `sync_command`），DN006 §4.1 的 brief 回执也只证明宿主接受 | `tsw/machine/runner.py`、`orchestrator.py`、`worker.py`、`schemas.py` | 会话适配器的能力 `SessionCaps.durable_delivery`；为 false 时：每次投递（brief、任务书更新通知、答复转达、继续）按 `operation_id` 记为待确认；worker 之后的任何 tsw 调用（`whoami` 带 `brief_revision`、其他工具）即确认；`sync` 列出超过时限仍未确认的投递，主会话按原 `operation_id` 重投（worker 对重复投递只确认不重做，DN006 §4.1），`attention` 中提示 | Claude 为 true：不记待确认，`sync` 输出不变 |
| 写给模型或用户的宿主文字（“重启 Claude 会话”等） | `tsw/roles.py`、`tsw/host/self_update.py` 中的提示 | §3.6 的词表 | — |

不在此列：`tsw/review/claude.py`、`tsw/review/models.py` 是评审器 `claude-headless` 的实现（DN013 §4，与主宿主无关），留在原处；`tsw/workspace.py` 中的 `CLAUDE.md` 只是任务书列出的仓库指令文件名（`AGENTS.md`、`CLAUDE.md`、`.github/copilot-instructions.md` 都列），与宿主无关。

**Claude 不变**：§4 的渲染、hook 与 MCP 比对之外，Dashboard 页面的会话链接、`tsw host update-plan` 与 `tsw setup plan` 的输出同样做快照比对。

## 4. 怎样保证 Claude Code 宿主的行为不变

第 2 步（T405）的 PR 必须附以下证据：

1. **渲染逐字节比对**：第 2 步开始前，在 main 上用固定的数据目录夹具运行 `tsw host render`、`tsw setup plan`、一次 `attempt_start`（预启动与派发各一次）、例行会话与备用会话的指令生成，把产物提交为 `tests/fixtures/claude/golden/`；之后的单元测试逐字节比较。夹具在第 2 步之内不得修改，需要修改即说明行为变了，停下来说明原因并取得用户确认。
2. **hook 输出比对**：全部录制的 Claude hook 样本在改动前后的输出字节与退出码相同（§3.4）。
3. **MCP 表面比对**：Claude 会话的 `tools/list`（每个角色）与工具描述快照相同（§3.3、§3.6）。
4. **测试**：全部 CI 层级通过；Claude 专属测试只移动、不改断言（§3.8）。
5. **live**：在最终 head 上运行 Claude 的 `host-e2e`、`routine-e2e`、`handoff-e2e`、`change-e2e`、`title-e2e`、`spare-e2e` 与 `reviewer`（[testing-layers.md](../development/testing-layers.md)：改动触及宿主集成与会话适配器）；合并后在 main 上 `tsw host render` 后再跑一次 `host-e2e`，确认真实数据目录的 render 无变化（`written` 中没有内容变化的文件）。
6. **契约只增**：新事件、新字段、新能力、新配置键与新选项列在 PR 中；没有删除或改名。

## 5. 第 2 步与第 3 步的分界

### 5.1 第 3 步只改的目录

| 目录 | 内容 |
| --- | --- |
| `tsw/hosts/copilot/` | Copilot 宿主集成（render、插件文件生成、`text_slots`、`vocabulary`、`HookCodec`、`call_identity`、安装步骤）与 `copilot-app` 会话适配器的能力声明和回执校验 |
| `tests/<层级>/hosts/copilot/`、`tests/fixtures/copilot/` | Copilot 的 unit、component、surface 测试与录制样本 |
| `tools/live/hosts/copilot.py`、`tools/live/scenarios/copilot-*.json` | Copilot 的 live 驱动与场景 |
| `docs/design/copilot/` | Copilot 宿主的设计与实现记录 |

注册表 `tsw/plugins/registry.py` 中加一行登记 Copilot 插件是唯一允许的核心文件改动（一行，评审时核对）。Copilot 的数据目录文件（插件清单、hooks、MCP 注册、`AGENTS.md`、skill）全部由 render 生成到数据目录，不在仓库中另建插件包目录（[CP006 §1](copilot/CP006-plugins.md)）。

### 5.2 第 3 步发现必须改核心时

停下来，不在第 3 步中顺手改：worker 用 `question` 交主会话，由主会话与用户决定另开一个核心任务（按第 2 步的方式与证据），合并后第 3 步再继续。典型情况：需要新的槽位（§3.5）、新的中性动作或能力字段、新的账本字段。

### 5.3 T405（第 2 步）的验收要点

- §3.1–§3.9 每项按本文实现，文件改动与本文的表一致（不一致处先改设计）。
- §4 的六项证据齐全：Claude 渲染逐字节相同、hook 与 MCP 表面相同、全部 CI 层级通过、Claude 专属测试只移动、Claude live 场景在最终 head 与合并后通过、契约只增。
- 假宿主插件（`tests/fixtures/fake_host/`）能走通：render（槽位齐全与缺失两种）、`attempt_start` 不建 worktree、回执登记宿主建的 worktree（`attempt.worktree_adopted`）、按 `_meta` 解析身份（共享进程）、护栏对中性动作判断并在异常时放行、评审取登记的 worktree、归档顺序。
- `tools/gate.py --host claude-code` 与不带 `--host` 都通过；规则文档（testing-layers、ci）的改动经用户确认。
- 之后第 3 步只需改 §5.1 的目录：T405 的报告逐项列出 Copilot 插件要实现的接口与槽位清单。

### 5.4 T406（第 3 步）的验收要点

- 改动只在 §5.1 的目录（加注册表一行）；PR 中列出 `git diff --stat` 证明。
- 按 [CP006](copilot/CP006-plugins.md)、[CP008](copilot/CP008-guardrails.md)、[CP010](copilot/CP010-sessions.md)、[CP012](copilot/CP012-host-integration-and-hooks.md)、[CP013](copilot/CP013-session-adapter.md)、[CP019](copilot/CP019-routine.md) 实现：render、hooks 与护栏（Copilot 工具名与补丁路径）、按 `_meta` 取身份、delegated 派发与回报、宿主建的 worktree 的登记与归档顺序、例行会话、`tsw setup` 的 Copilot 步骤。
- Claude 不变：§4 第 1–4 条照旧通过（Copilot 的改动不应让它们有任何变化）；Claude 的 `host-e2e` 在最终 head 上通过。
- Copilot live 场景在本机通过：主会话派发一个 worker（App 建 worktree、tsw 登记）、worker 报到与提问、自评审、提交与回报、主会话核验、验收后归档（worktree 在合并后才被删除）。
- CP001 §4 的待验证项 V1–V5 逐项给出实测结果，不成立的按该表的处理落实（V1 不成立时规则强度改为 advisory，并修订 CP012 §1 与 DN012 §3）。
- 版本基线：在 CP001 中记录实测的 Copilot app 与运行时版本；App 升级后重跑 Copilot live 场景。

## 6. 对其他文档的影响

- [DN012 §3](DN012-host-integration.md)：`copilot` 一行按 [CP012](copilot/CP012-host-integration-and-hooks.md) 改写，规则强度改为 enforced（阶段 0 实测）。
- [DN013 §1、§3](DN013-session-adapters.md)：`SessionCaps` 增加 §3.2 的字段；`copilot-app` 一行按 [CP013](copilot/CP013-session-adapter.md) 改写，动作映射移到 CP013。
- [DN006 §9](DN006-plugin-layer.md) B1：按阶段 0 实测结论改写。
- DN003（配置键 `repositories.<id>.host_project`、`init --host`）、DN015 §1（宿主建的 worktree 与 `tsw-claim`）、DN037（归档顺序）、DN038（`move_into_dir`）由第 2 步在实现时按本文修订（同一 PR）。

## 7. 第 2 步的实现记录（T405）

本节记录 T405 怎样实现 §3，以及与 §3 的表不一致处（§5.3 第 1 条：不一致处先改设计，这里就是改动）。

### 7.1 接口与注册（§3.1）

- `tsw/plugins/api.py`：`HostIntegration`、`SessionAdapter`、`HostCaps`、`HostVocabulary`、`CallIdentity`、`HookCodec`、`TurnReader`（一轮的来源，§3.6）、`SessionInbox`（投递，§3.9）、`AppProcess`（§3.9）、`Registration`；`PLUGIN_API = 1`。中性的 hook 类型（`ToolCall`、`HookEvent`、`Decision`、`HookOutput`）在 `tsw/guard/actions.py`。
- `HostIntegration` 在 §3.1 的伪代码之外还有：`render_sources()`、`update_plugin(env)`、`render_restart()`、`installed_copies(env)`、`setup_steps()`（宿主的安装步骤对象，Claude 为 `tsw/hosts/claude_code/install.py`；`tsw/setup/steps.py` 调用它的 `find_claude`、`desired_env`、`plugin_state`、`plugin_actions`、`install_plugin`、`settings_path`、`manual_settings_text`、`read_settings`、`settings_diff`、`settings_ownership`、`RULE_NAMES`、`apply_user_settings`、`remove_plugin`、`remove_user_settings`，`tsw host update-plan` 调用 `user_auto_rules`）、`auto_mode_rules()`、`session_notice(env)`、`turns()`、`session_inbox()`、`app_process()`、`owned_file(home, path)`、`memory_file(path)`、`skills_dir(home)`（宿主 render 的 skill 目录，任务书据此列出数据目录的 skill 与 gh-account skill）、`clear_worker_settings(workdir)`。`render_instructions(home)` 不带 config：宿主自己读。`SessionAdapter` 有 `capabilities()`、`session_href(ref)`、`check_worktree(worktree)`。
- `tsw/plugins/registry.py`：`PLUGINS`（`tsw.hosts.claude_code`、`tsw.hosts.codex`、`tsw.plugins.reviewers`）；环境变量 `TSW_PLUGINS`（以 `os.pathsep` 分隔的模块）追加插件，测试的假宿主用它。`Registration.call_identities` 把 `TSW_HOST` 的取值对应到读 `_meta` 的函数：Codex 没有宿主集成，只有这一项（`tsw/hosts/codex/`）。
- `catalog.py` 的 `SESSIONS`、`HOST_INTEGRATIONS`、`PERMISSION_NAMES` 在第一次使用时从注册表读取，注册的插件变化（`TSW_PLUGINS`）时重新读取。评审器（`codex-app-server`、`codex-exec`、`copilot-cli`）在 `tsw/plugins/reviewers.py` 登记，实现留在 `tsw/review/`；`claude-headless` 随 Claude 插件登记。
- 搬到 `tsw/hosts/claude_code/` 的模块：`claude_code.py`（改名 `integration.py`）、`claude_install.py`（`install.py`）、`plugin_copy.py`、`transcript.py`、`session_inbox.py`（§3.9 的投递）。§3.1 表中的 `tsw/host/render.py` 是槽位渲染（§3.5），Claude 的 render 仍在 `integration.py`。

### 7.2 宿主建的 worktree（§3.2）

- 投影不在 `attempts` 上加列，而是新表 `adopted_worktrees`（task、attempt、仓库、路径、分支、head、来源、序号）：只由新事件写入，旧投影仍有效，不必提升 `REDUCER_VERSION`、不必 `ledger rebuild`（与 DN037 的 `session_titles` 同法）。
- `attempt_start`：worker 适配器 `host_worktree` 且不能 `open_existing_dir` 时不建主仓库 worktree，结果与事件带 `create`：`repo`、`host_project`、`base`（远程分支）与 `remote`、建议的 `branch`；接手上一个 attempt 时 `base`/`branch` 为它的分支，另带 `base_commit` 与 `takes_over`，它有未提交的改动时以 `takeover_uncommitted` 拒绝并列出改动。没有 `repositories.<id>.host_project` 时以 `host_project_missing` 拒绝；`base_ref` 不是 `<remote>/<分支>` 时以 `base_ref_not_remote` 拒绝（配置校验也检查）。
- `attempt_reconcile` 新增可选输入 `worktree: {path, branch}`；这类适配器的仓库任务没有它时以 `worktree_missing` 拒绝，校验不过时以 `worktree_rejected` 拒绝并列出原因；其他适配器带它时以 `worktree_unexpected` 拒绝。校验先问适配器（`check_worktree`，宿主自己对回执字段的约定），再由核心检查；通过时在 `attempt.bound` / `attempt.prestarted` 之前记 `attempt.worktree_adopted`，并在 worktree 的私有 git 目录写 `tsw-claim`。任务书的“仓库与 worktree”说明 worktree 由宿主新建、基线，接手时写明先把分支重置到哪个提交。
- 读 worktree 的地方：`tsw/host/identity.py`（可写路径、`cwd_consistent`、`listing_identity`）、`tsw/review/run.py`（评审目录）先取登记的 worktree。`tsw/machine/worker.py` 的 `worktree_clean` 是 worker 的声明，不读路径；`tsw/guard/rules.py` 的规则按可写路径判断，自动认登记的 worktree，不另改。
- 归档顺序：`session_check` 在 `close_deletes_dir` 的会话要归档、而登记的 worktree 有未提交的改动或当前提交不在任何远程分支中时，返回 `action: hold` 与原因（新的取值），不给出归档。
- `tsw-claim` 的有效条件：数据目录声明了 `claim_sessions`；账本是否登记了这个 worktree 由身份解析决定（未登记的 worktree 中的会话不是 worker）。

### 7.3 身份（§3.3）

- `HostIntegration.call_identity(env, meta)` 或 `Registration.call_identities`；`tsw/host/identity.py` 的 `session_from_meta` 调用它们。hook 的会话 ID 由 `HookCodec.decode` 放进 `HookEvent.session_id`。
- 绑定标记：`open_existing_dir` 为 false 的 worker 适配器（`attempt_start`）与例行会话适配器（`routine_start`）的 prompt 末尾多一行，事件带 `binding`；`whoami` 的可选参数 `binding` 记 `attempt.session_seen`（例行代次的不带 task）。关联后的会话是待绑定会话，即使会话目录就是数据目录；持有调度租约的主会话不能关联。标记的 attempt 或例行代次不再等待会话（代次失效、`not_created`、登记了别的会话）时不能再关联（`binding_stale`），已关联的会话成为 revoked，不会回落为主会话。宿主的 session-start hook 带首条提示时（`HookEvent.prompt`），规则从中找到标记并同样关联（`tsw/host/binding.py`，与 `whoami` 共用）。MCP server 与命令行的会话门禁也认宿主从进程环境给出的会话（`call_identity(env, None)`），`CallIdentity.cwd` 作为本次调用的会话目录。
- `tools/list` 中 `whoami` 的 `binding` 与 `attempt_reconcile` 的 `worktree` 只对需要的宿主列出（按配置的 worker、例行会话适配器的能力）：工具总接受这两个参数，Claude 的 `tools/list` 与改动前逐字节相同（§4 第 3 条）。

### 7.4 护栏（§3.4）

- `tsw/guard/rules.py` 的 `Rules` 对 `HookEvent` 判断；`ToolCall.kind` 为 `write`、`run`、`read`、`start_session`、`timer`、`mcp`、`other`；`write` 的 `target` 之外，`targets` 是同一调用还写的文件（一次改多个文件的补丁），写入规则逐个检查。`run` 带 `check_command`：命令规则只检查它为真的调用（Claude 的 `Bash` 为真、`PowerShell` 为假，与原来相同），由 codec 决定。
- `tsw/hosts/claude_code/hooks.py`：Claude 的 codec，以及测试用的 `Guard(home, env, payload).run(event)`（返回 Claude 的输出字典）。
- 启动器找不到 tsw 时：不在启动器里按宿主名查表，而由宿主的 hook 注册给出 `--fallback <放行的输出>`，启动器原样输出（§3.4 表中“按 `--host` 输出”的改动：这样第 3 步不改 `plugin/bin/tsw_launch.py`）。`tsw guard` 接受 `--host` 与 `--fallback`（运行时不认识这个宿主、或数据目录不存在时也输出它）；hook 的退出码经 `HookOutput.exit_code` 传出；事件名的可选值是已注册宿主的 codec 声明的事件。

### 7.5 槽位（§3.5）

- 标记各占一行：`<!-- slot: <名称> -->` 与 `<!-- /slot -->`；不允许嵌套。槽位按来源与序号命名（`worker-1`、`orchestrate-12` 等），连续的宿主相关段落合为一个槽位。清单在 T405 报告中。
- 来源的副本检查比较“按当前宿主渲染后的来源”与副本：`tsw/roles.py` 的 `rendered_source(slots)`；比较原始来源的两个 Claude 测试改为比较渲染后的来源（§3.5 重新定义了这项检查）。

### 7.6 词表（§3.6）

- `tsw/plugins/words.py`：`w(key)`、`fill(text)`（`{w:key}` 占位，用于工具与 schema 的描述，在 `tools/list` 与 `tsw tool list` 时填入）、`using(host)`（一次调用，`run_tool`、MCP 调用、hook 规则）与 `adopt(host)`（整个进程：命令行、MCP server、安装）。
- 词表的键：`send_message`、`archive_session`、`set_title`、`clear_session`、`change_directory`、`start_session`、`set_title_short`、`archive_session_short`、`get_session`、`get_session_short`、`detach_session`、`detach_session_short`、`ask_box`、`timer_create`、`timer_delete`、`teams_fetch`、`app`、`app_session`、`host_session_label`、`plugin_label`、`settings_label`、`settings_reason`。一致性套件检查每个宿主都有核心用到的全部键。
- 例行会话的取数工具（原 `FETCH_TOOLS` 按宿主名的表）改为词表的 `teams_fetch`；`tsw.direct` 的会话标记来自各宿主的 `session_markers`。`DISARM_DO`、`FALLBACK_DO`、`RENDER_HINT`、`RESTART_STEP` 等旧名在访问时按当前宿主生成（模块的 `__getattr__`），导入时不加载插件。

### 7.7 配置与 `tsw init`（§3.7）

- 新键 `repositories.<id>.host_project`；新校验（按能力）：`host_worktree` 适配器的 `base_ref` 须为远程分支；`move_into_dir` 为 false 时开启的备用会话池 `count` 须为 0；宿主没有 `update_on_app_close` 时 `update.auto_on_app_close` 须为 false。
- `tsw init --host <宿主>`：新数据目录的配置写入 `plugins.host_integration` 与该宿主的 `default_config()`（各角色的会话适配器、它需要的能力相关设置），worker 说明按它渲染；已有配置不改。

### 7.8 测试按宿主（§3.8）

- 只测 Claude 宿主的测试文件移到 `tests/<层级>/hosts/claude_code/`（unit：`test_auto_update`、`test_workdeck_source`、`test_setup_rules`；component：`test_auto_update`、`test_host`、`test_worker_instructions`、`test_setup`、`test_workdeck_source`、`test_claude_golden`（新）；surface：`test_auto_update_surface`、`test_host_surface`、`test_setup_surface`）。
- 假宿主插件 `tests/fixtures/fake_host/`；核心能力的测试 `tests/component/test_fake_host.py`，一致性套件 `tests/conformance/test_host_plugins.py`（按注册表的每个宿主与适配器参数化）；use case `UC-HOST-015`。
- Claude 的不变证据：`tests/fixtures/claude/golden/`（§4 第 1 条，在改动前从 main 生成）与 `tests/component/hosts/claude_code/test_claude_golden.py`；`TSW_TEST_TRACE=<目录>` 记录每个测试在进程内看到的 hook 输出、工具结果与 MCP 结果，改动前后各跑一次比较（§4 第 2、3 条）。
- `tools/gate.py --host`：其他宿主的测试不运行，目录检查的覆盖问题只作为“未验证”报告，完整的覆盖检查由不带 `--host` 的运行（CI）做。
- live：场景 JSON 带 `host`（默认 `claude-code`）；`tools/live.py` 按它加载 `tools/live/hosts/<宿主>.py`，驱动定义了 `run(argv)` 时整个场景交给驱动（第 3 步的 Copilot 驱动这样做），Claude 的驱动不定义，照旧由 `tools/live.py` 运行。

### 7.9 其他耦合点（§3.9）

- 会话链接：`SessionAdapter.session_href`；没有 `adapter` 的旧 attempt 视为 `claude-app`（T405 之前只有它）；主会话的链接用 `roles.orchestrator.session`。
- 投递：`tsw/host/delivery.py` 取当前宿主的 `session_inbox()`；没有时（`dashboard_delivery` 为 false）不投递，Dashboard 的回答、新建任务与验收对话框都返回 `unsupported` 与宿主给出的原因（不提示重开主会话），用户在会话中直接输入（DN025 第 4 项）。§3.9 表中“写进主会话的 inbox”的退路不实现：DN025 已规定这种情况由用户在会话中回答。
- 关闭宿主应用时更新：`AppProcess(image, label, is_main)`；文字中的应用名取自它。
- 投递确认：`durable_delivery` 为 false 的适配器，任务书的投递（`attempt.bound`、`attempt.brief_delivered`）带 `delivery`（`operation_id`、`kind`），投影表 `deliveries`；worker 的任何 tsw 调用记 `attempt.delivery_confirmed`；`sync` 在超过 10 分钟仍未确认时列出 `unconfirmed_deliveries`。答复转达与“继续”的投递是第 3 步按需补充的投递种类（只增字段，不另加事件）。

### 7.10 第 3 步（T406）要实现的接口与槽位

| 位置 | 内容 |
| --- | --- |
| `tsw/hosts/copilot/__init__.py` | `register()`：宿主集成 `copilot`、会话适配器 `copilot-app`（`open_existing_dir=false`、`host_worktree`、`close_deletes_dir`、`move_into_dir=false`、`durable_delivery=false` 等）、`permission_names`、`call_identities["copilot"]` |
| `HostIntegration` 的全部方法（§7.1） | render（`AGENTS.md`、skill、`render_roles(home.root, text_slots())`、插件清单与 hooks：hooks 命令带 `--host copilot --fallback {}`）、`text_slots()`（全部槽位，T405 报告列出）、`vocabulary()`（§7.6 的全部键）、`hook_codec()`（含 `preMcpToolCall` 的 `local`）、`call_identity`、安装与更新、`setup_steps()`、`app_process()`、`session_inbox()` 等 |
| `tools/live/hosts/copilot.py` | `run(argv)` 与 `tools/live/scenarios/copilot-*.json`（`host: copilot`） |
| `tsw/plugins/registry.py` | `PLUGINS` 中加一行 `tsw.hosts.copilot` |

## 8. 第 3 步发现的核心改动（T423）

T406 按 §5.2 把需要改核心的五项记为 follow-up（F-T406-1/2/3/4/8），由 T423 一次完成。每一项都是新的能力字段、接口参数或配置键，缺省值保持 Claude Code 的行为不变（§4：golden 不变，Claude 的 hook 与 MCP 表面不变）。

| 项 | 核心改动 | 缺省（Claude Code） | Copilot | 详见 |
| --- | --- | --- | --- | --- |
| hook codec 拿到数据目录与环境（F-T406-1） | `HookCodec.local(event, payload, home, env)`：`run_hook` 把已解析的数据目录与环境传给 codec 自己回答的事件；codec 需要再次进入核心入口时（Copilot 的批量 `preToolUse`）用它们，不再按 `os.environ` 重新找数据目录 | Claude 的 codec 忽略两个参数 | 批量 `preToolUse` 逐个调用时用传入的 `home` 与 `env`，命令行用 `--home` 指定其他数据目录时两边一致 | CP012 §3 |
| 例行会话的上下文清理在不能清空的宿主上换代（F-T406-2） | `SessionCaps.clear_context`（会话能清空自己的上下文）；为 false 时 `context_reset_hours` 到期不返回 `clear_context`，而是换代：例行会话删除定时并登记（`routine.disarmed` 带 `rotate: true`），`attention` 的 `routine` 为 `rotating`，主会话归档旧代次后启动新代次 | `true`：照旧 `clear_context` | `false` | DN019 §7–§8、CP019 §3 |
| 定时提示的标记按宿主能力（F-T406-3） | `HostCaps.timer_marked`（宿主自己给定时触发的提示加可识别的包裹）；为 true 时 CC-B8 不要求 `<scheduled-task>`，改为拒绝 worker 设定时 | `false`：照旧要求标记 | `true`（`<session_automation>`） | CP008 §3、§5 |
| 会话标题：改名尽力而为，谁改由适配器声明（F-T406-4） | `SessionCaps.rename_peer`（主会话能改其他会话的标题）；`session_check` 不再判断标题是不是用户改过的，与应有标题不同就改名（用户 2026-12-07，M-T423-2）；读取结果没有 `title` 时以 `name` 作为标题 | `rename_peer` 为 true，由主会话改名；用户改过的标题也改（Claude app 弹出确认，由用户决定） | `rename_peer` false：`rename` 带 `by: "session"`，由会话自己改名 | DN037、CP013 |
| 接班主会话的目标项目（F-T406-8） | 配置键 `control.host_project`（数据目录在宿主中的项目标识）；中性动作 `StartSession` 增加 `project`：宿主按项目建会话时，CC-B9 的接班例外只给目标项目等于它的调用 | 不用（Claude 按 `cwd` 判断） | `create_session` 的 `project_id`；没有登记时接班会话被拒，提示先登记 | DN003 §3.5b、CP008 §5、CP010 §1 |

接口变化只增：`plugin_api` 仍为 1。本版本的插件都在本仓库中随核心一起发布（`tsw/plugins/registry.py`），新方法与参数在同一个 PR 中为每个插件（含测试用的假宿主）实现。

## 9. 原生交互式选择框的中性动作扩展（T436，M-T436-1 已确认）

Copilot 宿主启用内置 `ask_user` 选择框（[CP016](copilot/CP016-native-ask-user.md)）需要核心护栏提供两项宿主无关的最小扩展，同样保持 Claude Code 的行为、渲染产物与 golden 快照完全不变：

| 项 | 核心改动 | 缺省（Claude Code） | Copilot | 详见 |
| --- | --- | --- | --- | --- |
| 原生提问工具结果捕获 | `ToolCall.kind` 增加 `ask_user`（附解析后的 `ask_outcome`：`accept` / `decline` / `cancel` / `other` 与 `ask_text`）；`Rules.on_post_tool` 对 worker 的 `accept` 记 `input.session_message` 并返回 `additionalContext`，对 `decline`/`cancel` 拒绝记账并提示降级；对主会话返回来源或取消提醒；`Rules.on_pre_tool` 对例行会话拒绝 `ask_user`（CC-B11） | `ClaudeCodeHookCodec` 永不产出 `ask_user`，行为完全不变 | `postToolUse` 捕获内置 `ask_user`（过滤 `workiq-fetch\|ask_user`） | CP016 §3、CP012 §2.1 |
| 禁止跨会话代答提问框（CC-B13） | `ToolCall.kind` 增加 `answer_peer_input`；`Rules.on_pre_tool` 对所有已识别角色拒绝该动作，防止代答结果经子会话 `postToolUse` 伪造用户本人来源 | `ClaudeCodeHookCodec` 永不产出 `answer_peer_input`，行为完全不变 | `preToolUse` 映射 `answer_session_input` 为 `answer_peer_input` 并拒绝 | CP016 §3.3、CP008 §3 |

主会话非阻塞提问（T474，M-T474-2）：`Rules.on_pre_tool` 拒绝主会话的中性 `ask_user` 动作（CC-B15），已打开表单的结果仍按上表处理。新增 `HostCaps.message_questions`（默认 `False`）；声明该能力的宿主只向主会话提供立即返回的 `present_question`，`reviewer_models` 同样提示列选项后结束本轮。Copilot 开启该能力（[CP016 §6.1](copilot/CP016-native-ask-user.md)），Claude Code 不开启且不产生该中性动作。

## 10. 会话文件目录与内置 PR 工具拦截（T439）

状态：已确认（M-T439-1）。为支持 Copilot 宿主把面向用户查看的展示文件同步到本会话 `files/`（[CP029](copilot/CP029-outputs-in-work-dir.md)）并防止内置 PR 工具覆盖 worker 会话标题（[CP008 §3](copilot/CP008-guardrails.md#3-解析copilot-的工具与-hook-输入)），核心增加两项最小、宿主无关的能力扩展；Claude Code 宿主的缺省取值使它的行为、MCP `tools/list` 与 golden 快照逐字节不变：

| 项 | 核心改动 | 缺省（Claude Code） | Copilot | 详见 |
| --- | --- | --- | --- | --- |
| 本会话展示文件目录与确定性同步工具（`stage_file`） | `HostCaps.session_files: bool = False` 与 `HostIntegration.session_files_dir(session_id, env) -> Path | None`；MCP 工具 `stage_file` 仅在配置宿主 `session_files=True` 时于 `tools/list` 列出，负责安全复制（含 worktree 镜像到 `work/<任务>/<attempt>/` 与相对图片资源复制）并格式化双链接；护栏 `Rules` 对 worker 放行本会话 `session_files_dir` 内的写入（逐级防符号链接逃逸与跨会话写入） | `session_files=False`、`session_files_dir` 返回 `None`；`tools/list` 不含 `stage_file`，护栏与 golden 不变 | `session_files=True`、`session_files_dir` 返回 `<COPILOT_HOME>/session-state/<会话 ID>/files` | CP029 §2、CP008 §3 |
| 拒绝内置开 PR 工具覆盖会话标题（CC-B14） | `ToolCall.kind` 增加 `create_pr`（纳入 `ToolCall.writes`）；`Rules.on_pre_tool` 对 worker 拒绝 `create_pr`，引导改用命令行 `gh pr create`（受 CC-B5 与 `gh-account` 约束且不触发宿主改名） | `ClaudeCodeHookCodec` 永不产出 `create_pr`，行为完全不变 | `preToolUse` 映射 `create_pull_request` 为 `create_pr` 并拒绝 | CP008 §3、CP013 |

## 11. 原地 MCP 重载能力（T451）

状态：已确认（M-T451-1）。为支持 GitHub Copilot app 下经 `/mcp reload` 零中断自我更新（[CP030](copilot/CP030-self-update.md)），核心按宿主能力扩展一项可选能力，Claude Code 的默认配置、更新计划与 golden 快照均保持不变：

| 项 | 核心改动 | 缺省（Claude Code） | Copilot | 详见 |
| --- | --- | --- | --- | --- |
| 原地重载 MCP server（`reload_mcp`） | `HostCaps.mcp_reload: bool = False`；`update.reload` 增加取值 `reload_mcp`（宿主 `mcp_reload=False` 时配置校验拒绝；`mcp_reload=True` 且用户未显式配置时自动派生为 `reload_mcp`）；`update-plan` 与 `tsw host update` 按该模式产出主会话 `/mcp reload` 步骤与 hooks 变更分级提示，仅 `ledger_rebuild` 或显式 `restart_host` 时推荐终端与重启 app | `mcp_reload=False`，默认 `restart_host`，行为与 golden 快照不变 | `mcp_reload=True`，默认 `reload_mcp` | CP030 §1–§4、DN003 §3.6 |
