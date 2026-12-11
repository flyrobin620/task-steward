# DN012 宿主集成（P1）

## 1. 它解决什么问题

主会话和 worker 都是某个宿主（Claude Code、Codex、Copilot）里的模型会话。要让它们按这套流程工作，宿主里必须先有三样东西，而每个宿主放这三样东西的方式都不同：

1. **流程说明**：主会话该怎么规划、派发、验收；worker 该怎么执行、自评审、提交。Claude 读 skill 与 `CLAUDE.md`，Codex 读 `AGENTS.md` 与 agent 定义，Copilot 读 `AGENTS.md` 与 `.github/skills/`。
2. **工具注册**：把 tsw 的 MCP 工具面挂进宿主。三个宿主都支持 MCP，但注册方式不同（`.mcp.json`、`codex mcp add`、Copilot 的插件）。
3. **规则执行**：把“只能写自己的执行目录”“未授权不能 push”“不能直接改账本”等规则交给宿主自己的强制机制。Claude 用 hooks，Codex 用沙箱可写根和命令审批，Copilot 也用 hooks（`preToolUse` 拒绝）。这样规则不靠模型自觉。

P1 就是负责为某个宿主**生成**这三样东西的插件。它在安装和配置变更时运行，生成文件后，运行时由宿主自己读取和执行；P1 自己不参与每一步调度。

没有 P1：模型不知道流程，也调不到 tsw 工具。没有 P1 的规则执行部分：越界写入只能事后在 G-ACCEPT 中发现。

`mcp-gate`（tsw 工具自身检查调用者角色、写入范围与授权）对所有宿主都一样，属于核心，不是插件。

## 2. 接口

```python
class HostIntegration(Protocol):
    name: str
    def capabilities(self) -> HostCaps: ...          # enforcement: enforced | advisory，覆盖的动作类型
    def render_instructions(self, roles: RoleSources, config: EffectiveConfig) -> list[GeneratedFile]: ...
    def render_tools(self, mcp: McpServerSpec) -> list[GeneratedFile]: ...
    def render_guards(self, policy: Policy, role: Role, scope: WritableScope) -> list[GeneratedFile]: ...
    def install_hint(self, data_dir: Path) -> str: ...   # 给手工安装者的说明，与 tsw setup plan 同源
    def install_plugin(self, checkout: Path) -> PluginReport: ...   # 把检出注册为插件来源并安装（DN009 §3）
    def apply_user_settings(self, home: Path, rules: list[str], backup: Path) -> SettingsReport: ...  # DN009 §7
    def remove(self, record: InstallRecord) -> RemoveReport: ...  # 卸载插件与自己加入的用户设置（DN009 §10）
    def update_plugin(self) -> PluginReport: ...          # 让宿主运行的插件与产品一致（幂等），报告前后状态
```

`tsw host render` 依次调用 `render_*` 与 `update_plugin`：产品更新后用户只运行这一个命令。各宿主让插件跟上产品的做法不同（Claude Code 要运行它自己的插件更新命令，见 CC012 §1），所以由宿主集成包装（用户 2026-11-09 决定）。`update_plugin` 只更新已安装的插件，不替用户安装，也不改宿主的设置。安装、改指插件来源与写宿主用户设置由安装脚本 `tsw setup` 经 `install_plugin`、`apply_user_settings`、`remove` 完成，在用户确认的安装流程中进行（DN009）。

**角色说明的单一来源**（T276，按用户 2026-11-12 给定的设计）：每类会话的流程说明只有一份来源，避免几份说明各自漂移。worker 的通用说明的来源是产品仓库的 `plugin/roles/worker.md`；以前写在宿主会话开始提示里的另一份精简规则已删除。

- **生成**：`tsw host render` 把它复制到数据目录的 `roles/worker.md`（只由 tsw 写入，会话写入被 hooks 拒绝，DN015 §4；不备份，恢复后重新 render）。`tsw init` 为还没有这份副本的数据目录写入一次；之后保持一致是 `host render` 的事。
- **使用**（用户 2026-11-12 澄清：“task prompt”指创建会话时的提示语，任务书是提示语引导它去读的实际任务）：主会话创建 worker 会话（派发时新建、预启动待命）时传给会话适配器的 prompt，开头是数据目录副本的全文，后接一句本会话的指令：派发时为“你是 TaskSteward 任务 <任务> 的 worker（attempt <attempt>）。先调用 whoami，再按任务书 runs/<任务>/<attempt>/brief.md 执行。”，预启动时为待命说明（先读任务书、等派发消息）。完整 prompt 由 tsw 生成：`attempt_start` 在结果中返回 `prompt`，主会话原样传入，不自己拼接或改写；事件 `attempt.start_requested` 记录所用说明的摘要 `worker_instructions_sha256`。任务书 `runs/<任务>/<attempt>/brief.md` 只写任务本身（标题、仓库（主仓库与附加仓库，DN039 §1）与交付、目标、验收、resume 资料），不附 worker 说明；任务书正文仍不复制进 prompt。
- **会话开始提示**：宿主在会话开始时注入的文本（Claude Code 的 SessionStart hook，CC012 §2）只给本会话特有的信息：任务、attempt、任务书路径、可写路径、是否待命，并指向提示语开头的说明与数据目录副本的路径，不重复其中的规则。
- **已有会话得知更新**：续用已有会话（投递给待命会话、需求变更、反馈后继续同一 attempt）不重新创建会话，说明已在它的首个 prompt 里。`attempt_start` 记下每个会话名得到的说明版本（数据目录 `cache/worker-instructions/<会话名>`，可重建的缓存，不是账本事实）。worker 的 SessionStart 与 UserPromptSubmit hook 把它与当前副本比较：不同时（`host render` 更新了说明），或没有记录时（本设计之前创建的会话，首个 prompt 里没有说明），在注入的文本中让会话完整重读副本 `roles/worker.md`、以它为准，然后记下当前版本，每个新版本只提示一次。worker 的每一轮都从一条消息开始（用户、主会话或唤醒），所以运行中的会话在下一轮就会得知。
- **上下文压缩或清空之后**（用户 2026-12-04 要求，T409；用户原话：“……同时给worker session加prompt强调给用户看的东西要放`runs/`下面？已经有这样的说法了吗？survive context compaction吗？”）：说明只在首个提示语中，宿主压缩上下文时把它连同之前的对话一起压成摘要，细则（例如 DN029 第 8 项的放置与登记规则）可能丢失；清空上下文时则完全没有。所以宿主报告会话是在压缩（Claude Code SessionStart 的 `source` 为 `compact`）或清空（`clear`）之后开始时，worker 的会话开始提示在本会话特有的信息之外，明确要求先完整重读数据目录的 `roles/worker.md` 与本任务的任务书（还没有任务书时只重读说明），以它们为准，再继续压缩前的工作；这次重读已包括最新版本，同一版本不再另行提示（记下当前版本）。由备用会话认领的 worker（DN038）绑定后同样是 worker，同样适用。
  - 恢复（`resume`，例如 app 重启后继续会话）不要求重读：宿主恢复的是会话已有的上下文，其中有首个提示语，或压缩后按上一条重读的结果。实测（T409，本机 worker 会话的 transcript）：自动压缩后宿主触发 `SessionStart:compact`（13 个 worker 会话）；app 重启后续用的会话触发 `SessionStart:resume`（55 个），频繁且上下文完整，每次重读只增加开销；`clear` 在 worker 会话中没有出现过，按宿主文档处理。
  - 新建（`startup`）与其他来源的提示不变；主会话与例行会话的会话开始提示不变。
- **副本缺失或不一致**：副本不存在，或与运行中的 tsw 旁边的来源（`plugin/roles/worker.md`）字节不同时，`attempt_start` 拒绝（`worker_instructions_missing` / `worker_instructions_stale`），提示用户运行 `tsw host render`。两种 purpose 都在任何写入之前检查：不建执行目录与 worktree，不写任务书，不记事件。不回退到产品仓库中的来源：不一致说明产品更新后还没有 render，此时主会话 skill 与插件副本同样过时，先 render 再创建会话才能让所有说明一起更新；产品仓库中的文件也可能正处于编辑中。运行的 tsw 旁边没有 `plugin/`（不是可编辑安装）时只检查副本存在。派发（`task_dispatch`）、投递与需求变更不创建会话，不检查副本。

## 3. 实现

| 实现 | 流程说明与工具注册 | 规则执行 | 规则强度 |
| --- | --- | --- | --- |
| `claude-code` | 插件：`.claude-plugin/plugin.json`、`.mcp.json`；数据目录：`CLAUDE.md`、主会话入口 skill `.claude/skills/tsw-orchestrate/SKILL.md`、主会话的 `handle-input`、`task-intake`（受理与写任务书）与渠道 skill、主会话与 worker 共用的 `gh-account`（按仓库选 gh 账号，CC006 §4），以及 worker 说明 `roles/worker.md`（`tsw host render` 生成） | PreToolUse / Stop / SessionStart hooks 调用 `tsw guard` | enforced |
| `codex` | `AGENTS.md`、`.agents/skills/tsw-orchestrate`、Codex 插件（`.codex-plugin/plugin.json`，MCP 条目带 `TSW_HOST=codex`）（[CX001 §4](codex/CX001-sessions-and-hosts.md)） | Codex hooks（接受 Claude 格式的 `hooks.json`，须用户信任后才运行）；`workspace-write` 沙箱的可写根 | 当前 advisory（T369）：hooks 未实际运行过，升级为 enforced 需按 CX001 §4 实测身份字段、工具拒绝与 Stop |
| `copilot` | 数据目录：`AGENTS.md`、`.github/skills/` 下的主会话 skill、worker 说明 `roles/worker.md` 的 Copilot 渲染；用户级的 tsw Copilot 插件（MCP 注册与 hooks，`tsw host render` 生成到数据目录 `copilot/plugin/`）（[CP006](copilot/CP006-plugins.md)、[CP012](copilot/CP012-host-integration-and-hooks.md)） | `preToolUse` 等 hooks 调用 `tsw guard`（[CP008](copilot/CP008-guardrails.md)） | enforced（T404 阶段 0 在 App 中实测 `preToolUse` 拒绝生效，[CP001 §3](copilot/CP001-sessions-and-hooks.md)）；用户级插件的 hooks 在仓库信任之前的会话中是否运行待第 3 步实测（CP001 §4 V1），不成立时为 advisory |
| `remote-hub` | 远程会话中枢的 controller 意图与 worker 指派模板 | 依所选会话宿主 | 依宿主 |

宿主声明为 `advisory` 时，Dashboard 页面和任务报告标注“规则为提示级”，并要求主会话在 G-ACCEPT 中额外核对写入范围（`git status` 与 diff 范围检查）。

各宿主集成的具体做法见实现文档：Claude Code 见 [CC012 §1](claude-code/CC012-host-integration-and-hooks.md)，它的护栏与权限规则见 [CC008](claude-code/CC008-guardrails.md)；GitHub Copilot app 见 [CP012](copilot/CP012-host-integration-and-hooks.md) 与 [CP008](copilot/CP008-guardrails.md)。接口在代码中的形式与宿主无关的核心改造见 [DN049](DN049-host-neutral-core.md)。规则强度描述的是机械检查覆盖的程度，不是安全强度（DN008）：`enforced` 表示宿主上有确定性的护栏，`advisory` 表示只能靠指令与事后核对。
