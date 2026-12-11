# DN041 评审模型的选择

用户 2026-11-21（主会话，针对 F-T325-2）：“评审模型应该是一个config（不止针对copilot-cli reviewer），安装时用户可以选择（更新安装体验）。更换时用户也可以选择（cli + chat）。应当使用合理的model list方法给一个list让用户选择。”

**配置**：`roles.reviewer.model` 与 `roles.reviewer.effort`（DN003 §3.1）对所有评审器通用，是本节唯一的配置，不新增键。tsw 不再为某个评审器写死模型：安装与更换时都从所选评审器在本机实际可用的模型中选。代码中的默认值（`codex-app-server` 为 `gpt-6-astra` / `medium`，`claude-headless` 为 `claude-sonnet-5-5` / `high`，`copilot-cli` 为 `gpt-6.1-sol` / `medium`）只在两处起作用：列表中有它时作为预选项，以及取不到列表时的建议值。

**取得模型列表**：tsw 对一种评审器启动它的命令行（可执行文件按 `roles.reviewer.executable`，进程树与评审相同，超时 60 秒），用宿主公开的列模型方法读回列表。只做握手与查询，**不调用模型、不计费**。每种评审器的方法与实测见实现文档：

| 评审器 | 方法 | 推理强度从哪里来 | 不列出的项 | 实现文档 |
| --- | --- | --- | --- | --- |
| `codex-app-server` | `codex app-server` 的 JSON-RPC `model/list`（按 `nextCursor` 分页） | 每个模型的 `supportedReasoningEfforts` 与 `defaultReasoningEffort` | `hidden` 的模型 | [CX041](codex/CX041-reviewer-models.md) |
| `copilot-cli` | `copilot --acp`（Agent Client Protocol）的 `initialize` 与 `session/new`，读 `models.availableModels` | `configOptions` 中 `reasoning_effort` 的选项（会话级，不按模型区分） | `auto`：每次由 Copilot 挑模型，与“实际模型须与配置一致”（DN004 §3.1）矛盾 | [CP041](copilot/CP041-reviewer-models.md) |
| `claude-headless` | `claude -p --input-format stream-json` 的控制请求 `initialize`（Agent SDK 的 `supportedModels()` 用的同一请求），读 `models`；隔离选项与环境变量与评审相同，所以用户设置中的网关决定列表 | 每个模型的 `supportedEffortLevels` | `default`：随用户的默认模型变化，评审总是显式传模型（CC004 §3） | [CC041](claude-code/CC041-reviewer-models.md) |

统一的结果：每个模型的 `id`（写进 `roles.reviewer.model` 的值，就是命令行 `--model` 接受的值）、名称、说明、支持的推理强度与默认推理强度，以及宿主自己的默认模型。列表只给出能写进配置的选项：推理强度只保留配置接受的 `low` 到 `max`（Codex 有的模型多一档 `ultra`，不列出）；`claude-headless` 只列 `claude-…` 模型与别名（网关自己的模型名无法按 CC004 §4 核实）。

**取不到列表时**（命令行不存在、未登录、超时、输出不是预期的协议）：不阻断安装与更换，给出原因。用户可以自己输入模型 ID（安装时建议值为现有配置或代码默认值），它标为“未核实”：第一轮评审按 DN004 §3.1 核实，模型不可用即判本轮失败，不回退。取到了列表而用户给的模型不在其中时拒绝（拼错，或宿主的策略不允许），除非用户明确要求写入列表外的模型（命令行 `--unlisted`）：宿主的列表可能不全（例如 Copilot 的管理策略只在调用时生效，CP041）。

**推理强度**：只能选所选模型支持的强度。预选顺序：现有配置（模型支持时）、代码默认值（模型支持时）、模型自己的默认强度。

**安装**（DN009 §6）：评审器之后再问两项，选 `none`（不做自评审）时不问：

1. 评审模型：从所选评审器的列表中选；预选现有配置或代码默认值（在列表中时），否则宿主自己的默认模型。
2. 推理强度：从所选模型支持的强度中选。

终端入口用方向键选择（DN048）；会话入口由 setup skill 在用户回答评审器之后运行 `tsw setup models --reviewer <评审器> --json` 取列表，再在对话中问。答案 `reviewer_model`、`reviewer_effort` 写到 `roles.reviewer.model` / `effort`（`codex-app-server` 也写入，显式记下用户的选择）。答案文件中没有这两项（早先版本保存的答案、非交互的 `install --answers`）时不取列表，用代码默认值，`check` 与 `plan` 给出警告（模型没有对照本机列表核实，安装后可以用下面的方式更换）。已有数据目录时安装不改配置（DN009 §5 第 3 步），只报告差异；改用下面的更换方式。

**更换：命令行**（用户本人在会话外的终端，DN021）：

- `tsw reviewer models [--reviewer <评审器>] [--json]`：只读，列出模型与支持的推理强度，标出当前配置；缺省为当前配置的评审器。
- `tsw reviewer set [--reviewer <评审器>] [--model <模型>] [--effort <强度>] [--unlisted] [--yes]`：没有给出的项在终端中用方向键选择（非交互运行时必须给全）；显示改动前后的值，确认后写入 `roles.reviewer.session` / `model` / `effort`（换评审器时 `fallback_session` 置为 `null`）。写入与 `config_change` 是同一实现：完整校验、`config.changed` 事件、原子替换文件（DN003 §7.1）。写入绑定到开始选择时读到的配置文件：选择期间配置被改过时拒绝写入，请用户重新运行；结果读回写入后的配置。换评审器时 `roles.reviewer.executable`（旧评审器的命令行）一并删除；它写在本机覆盖中时（tsw 不改本机覆盖，DN003 §5）拒绝更换，请用户先改该文件。`reviewer_models` 给出的 `ops` 示例同样处理。`roles.reviewer` 是权限类键：用户本人在终端运行这条命令就是授权，来源由 tsw 记为渠道 `user-cli`（`text` 为命令行本身），与 `tsw task accept` 相同；在任何宿主会话中运行都拒绝。不需要调度租约。

**更换：主会话 chat**：

- 只读 MCP 工具 `reviewer_models`（主会话）：输入可选的 `reviewer`，返回同样的列表、当前配置、配置文件摘要，以及写入用的 `ops` 模板。
- 用户在主会话中要求更换评审器、模型或推理强度时，主会话调用它，把选项交给用户选（Claude app 中用 `wrap_up` 的按钮，选项多时列出编号），不替用户选；再以用户选择时的原话为 `user_source` 调用 `config_change`（权限类键，DN003 §7.2）。tsw-orchestrate skill 写明这一做法。

**生效**：与其他配置相同，只影响之后开始的评审轮次；正在进行的一轮沿用开轮时的评审器与模型（DN004 §3.2）。

## 附录 A：备选方案存档

| 事项 | 采用 | 备选与不采用的原因 |
| --- | --- | --- |
| 评审模型列表的来源（DN041，T330） | 各宿主公开的列模型方法：Codex `model/list`、Copilot ACP `session/new`、Claude 控制请求 `initialize`；都不调用模型 | 代码中的固定清单：宿主更新与组织策略会让它过时（F-T325-2 的起因）；`copilot help config` 列出的模型：是 CLI 内置的清单，不反映本机账号可用的模型；Copilot 不存在模型时的报错：只说“不可用”，不列出可用模型（T330 实测）；Anthropic `GET /v1/models`：需要 API 密钥，不走用户设置中的网关，与 `claude -p` 实际可用的模型不一致；每次加载配置或每轮评审前核对列表：要启动宿主命令行，太慢，模型不可用时评审本来就会失败 |
| 命令行更换评审模型的授权（DN041，T330） | `tsw reviewer set` 记为 `user-cli` 渠道的用户本人操作（与 `tsw task accept` 相同） | 只在主会话中更换：用户要求“cli + chat”都能换；`tsw tool run config_change --role orchestrator` 加手写的 `user_source`：要持有调度租约，并要用户手写来源 JSON |
