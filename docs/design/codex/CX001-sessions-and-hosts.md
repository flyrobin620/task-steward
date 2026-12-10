# CX001 Codex 上的会话、角色与 worker 的聚合显示

- 状态：用户已确认（2026-11-29，T369）；CX013 §1.2 与 CX011 有原型实现，CX018 §1 有 POC（workdeck 一侧在 workdeck 仓库的本机分支，未合并），正式实现见 §6 与 T369 的 follow-up
- 日期：2026-11-29
- 实现：[DN001 总体架构](../DN001-architecture.md) · [DN006 插件层](../DN006-plugin-layer.md)
- 相关：[CX004 Codex 评审器](CX004-reviewer.md) · [CP004 Copilot CLI 评审器](../copilot/CP004-reviewer.md) · Claude Code 的对应文档 [CC001](../claude-code/CC001-sessions-and-hooks.md)

## 1. 范围

本文回答：没有 Claude Code 与 Claude 模型、只有 OpenAI GPT 系列（经 Codex）以及 GitHub Copilot 提供的 Grok、MAI Code 等模型时，tsw 的各角色由哪个宿主承担，Codex 上缺什么、用什么代替，以及 Codex 没有“子会话”时 worker 会话怎样组织与聚合显示。与宿主无关的规则见 DN001、DN006；Copilot app 作为宿主的研究见 T277 报告（`docs/design/copilot/` 尚无 CP001）。

证据标记：**[实测]** 本机运行得到（T369，codex-cli 0.163.0，Codex 桌面 app 26.1023，Copilot CLI 1.0.117）；**[静态]** 读已安装程序的内置文本、协议 schema 或本机数据库结构（只读副本，不读会话正文）；**[推断]** 由以上推出、没有直接验证。

## 2. Codex 的宿主能力与 Claude Code 对照

| Claude Code 依赖的能力 | Codex 上的对应 | 证据 | 结论 |
| --- | --- | --- | --- |
| 流程说明：数据目录 `CLAUDE.md` 与项目 skill | 读 `AGENTS.md`（从会话目录到 git 根）；skill 在 `.agents/skills`、`~/.codex/skills` 与插件中；`project_doc_fallback_filenames` 可让它也读 `CLAUDE.md` | [静态] 协议有 `skills/list`；本机插件缓存中的 skill | 可替代：render 为 Codex 生成 `AGENTS.md` 与 `.agents/skills/tsw-orchestrate` |
| 插件（skill、MCP、hooks 一起分发） | Codex 插件：`.codex-plugin/plugin.json`，可带 `.mcp.json`、`hooks/hooks.json` 与 skill；`codex plugin`、marketplace | [静态] 本机 `~/.codex/plugins/cache/*/.codex-plugin/plugin.json`；`codex features list` 中 `plugins` 为 stable | 可替代 |
| MCP 注册 | `config.toml` 的 `mcp_servers`、`codex mcp add`、插件 `.mcp.json`；`thread/start` 的 `config` 可只为一个线程注册 | [实测] 按线程注册的探针 server 启动、被调用 | 已有 |
| MCP 中的会话身份（Claude：`CLAUDE_CODE_HOST_SESSION_ID`） | MCP server 进程环境中**没有**线程 ID；每次 `tools/call` 的 `_meta` 带 `threadId`、`sessionId` 与 `x-codex-turn-metadata`（`thread_id`、`turn_id`、`model`、`sandbox_mode`、工作区） | [实测] 探针 server 的环境中没有 `CODEX_*`；`tools/call._meta` 原样记录 | 可替代：按每次调用的 `_meta` 取调用者（CX011） |
| MCP server 进程的目录 | 线程的 `cwd` | [实测] | 已有，用于一致性检查 |
| hooks（SessionStart、UserPromptSubmit、PreToolUse、Stop） | `hooks` 为 stable：`sessionStart`、`userPromptSubmit`、`preToolUse`、`permissionRequest`、`postToolUse`、`stop`、`subagentStart/Stop`、`preCompact`、`interrupt`；接受 Claude 格式的 `hooks.json`（PascalCase 事件名、`matcher`）；来源有用户、项目 `.codex/hooks.json`、插件、托管配置；**项目与用户 hooks 须先被信任**（`trustStatus: untrusted` 时不运行），`--dangerously-bypass-hook-trust` 可越过 | [实测] `hooks/list` 列出探针的 6 个事件，均为 `untrusted`，未运行；[静态] 协议 schema 的 `HookEventName`、`HookTrustStatus` | 可替代，前提是用户信任 tsw 插件的 hooks；hook 的输入输出格式与 Claude 是否完全一致未实测 |
| 写入范围的强制 | 沙箱 `workspace-write` 与 `writable_roots`；`approvalPolicy`；`permissionRequest` hook | [实测] 本机 Windows 上 `workspace-write` 线程中的 shell 命令全部失败（“shell setup failed”，沙箱初始化失败；T360 也遇到） | 有机制，但本机 Windows 沙箱不可用（§6 缺口 G1） |
| 新建会话（Claude：`start_session`，只能在用户的 turn 中） | 两条路：桌面 app 给模型的 `codex_app` 工具 `create_thread`（delegated，CX013 §1.1）；或 tsw 直接经 `codex app-server` 的 `thread/start`（direct，CX013 §1.2），任意 `cwd`、模型、沙箱 | [静态] 桌面 app 内置工具定义；[实测] `thread/start` | 可替代；direct 方式没有派发窗口限制 |
| 投递消息（Claude：`SendMessage` / inbox pipe） | `send_message_to_thread`（delegated）；`turn/start`（direct）；`codex queue --thread <名称或 UUID>`：消息存入 `~/.codex/queue_1.sqlite`，任何客户端下次加载该线程时作为一轮运行 | [实测] `codex queue` 按名称投递，`thread/resume` 后自动运行并回复 | 已有 |
| 会话身份与按名找回（DN006 §4.1 关联标记） | `thread/name/set`；`thread/list` 的 `searchTerm`（标题子串）、`cwd`（精确匹配）；线程**跑过一轮之后**才能列出 | [实测] 建线程后立即列出为空，跑完一轮后按名称与目录都能找到（含 `useStateDbOnly`） | B7 在“跑过一轮后”成立 |
| 父子会话（Claude：侧栏子会话；Copilot：`creator_session_id`） | **没有**：桌面 app 的 `list_threads` 说明 “All tasks are peers regardless of whether they were delegated”；只有原生子代理（`spawn_agent`）有 `parent_thread_id`（`thread_spawn_edges`） | [静态] 工具说明；本机 `state_5.sqlite` 结构 | 缺口，按 CX018 由账本聚合 |
| 唤醒主会话 | delegated：主会话 `wait_threads`（最多 8 个线程，任一完成或需要关注即返回）；worker 用 `send_message_to_thread` 回报（工具说明要求用户授权）；direct：`turn/completed` 通知、`codex queue` | [静态]；[实测] `turn/completed` | 可替代 |
| 会话标题与归档 | `thread/name/set`、`thread/archive`、`codex archive <名称>`；delegated：`set_thread_title`、`set_thread_archived` | [实测] 按名称归档 | 已有 |
| 侧栏分组 | 线程分组（section）：`threadSection/create`、`thread/section/move`（“独立持久化、用户可见、跨客户端同步”）；delegated：`create_sidebar_section`、`move_thread_to_sidebar_section`；置顶 | [静态] 协议 schema 与 app 工具 | 已有，用于 CX018 |
| 定时（例行会话；Claude：`CronCreate`） | 桌面 app 的自动化：`kind = "heartbeat"` 带 `target_thread_id` 与 `rrule`（如每 10 分钟）在**同一线程**中运行；模型工具 `automation_update` | [静态] 本机 `~/.codex/automations/*/automation.toml` 的字段 | 可替代（`timer`），只在桌面 app 运行时生效 |
| 用户 turn 的判断（G-WINDOW、提醒预启动） | direct 方式不需要；delegated 方式由 app 的工具说明约束（“只在用户明确要求时”），每次 `create_thread` / `send_message_to_thread` 默认弹出批准（`approval_mode: prompt`） | [静态] 内置插件 `codex-app-tools` 的 `.mcp.json` | 需调整：用户批准或把这两个工具改为 `approve` |
| 模型 | `gpt-6.1-sol`、`gpt-6-astra`、`gpt-6-sol`、`gpt-6-luna`、`gpt-5.6-*`、`gpt-5.5` | [实测] `tsw reviewer models` | — |

## 3. 没有 Claude 时的角色组合

| 角色 | 推荐 | 备选 | 理由 |
| --- | --- | --- | --- |
| 主会话 | Codex 桌面 app 中在数据目录打开的线程，`gpt-6-astra`（或 `gpt-6.1-sol`），高推理强度 | Copilot app 中的会话（T277） | 用户看得到、能对话；Codex 有 hooks、插件与 MCP；身份按 CX011 |
| worker | Codex 线程，`gpt-6-astra`；短期由 tsw 经 app-server 直接创建（CX013 §1.2），桌面 app 中可见、可接着用 | 桌面 app 的 `create_thread`（CX013 §1.1）；Copilot app 会话，可选 `mai-code-2`、`grok-4.7` | direct 方式能指定目录、模型与沙箱，没有派发窗口与批准弹窗 |
| 例行会话 | 桌面 app 的 heartbeat 自动化，目标为数据目录 `routine/` 中的线程 | 主会话每轮 `sync` | 与 Claude 的会话内定时同构 |
| 评审器 | `copilot-cli` 用 `grok-4.7` 或 `mai-code-2`（与 worker 的 GPT 不同家族，视角独立） | `codex-app-server` / `codex-exec`（GPT，与 worker 同家族时配置校验警告） | T369 live 实测两种模型的全量与增量评审都通过（§5） |

配置示例（DN006 §6 的覆盖片段写法；`codex-app-server` 承载 worker 要等 CX013 §1.2 进入实现）：

```json
{
  "plugins": {"host_integration": "codex", "sessions": ["codex-app-server", "copilot-cli"], "human_channels": ["in-session"]},
  "roles": {
    "orchestrator": {"session": "codex-app-server", "model": "gpt-6-astra", "effort": "high"},
    "worker": {"session": "codex-app-server", "model": "gpt-6-astra", "effort": "high", "permission_mode": "edits"},
    "reviewer": {"session": "copilot-cli", "fallback_session": null, "model": "grok-4.7", "effort": "medium"}
  }
}
```

此处原有的内容已移到独立文档：[CX013 Codex 会话适配器](CX013-session-adapters.md)、[CX011 Codex 上的角色解析](CX011-role-resolution.md)。

## 4. hooks、插件与护栏

- 插件：在现有 `plugin/` 加 Codex 清单 `.codex-plugin/plugin.json`（指向同一 `.mcp.json` 与 `hooks/hooks.json`；MCP 条目加 `TSW_HOST=codex`），数据目录生成 `AGENTS.md` 与 `.agents/skills/tsw-orchestrate`。
- hooks 的信任：Codex 不运行未信任的 hooks。安装时由用户在 Codex 中信任一次 tsw 插件的 hooks；未信任时 SessionStart 不注入说明，由主会话 skill 与 `whoami` 补足。
- 规则强度：**当前 advisory**（DN012 §3）。信任只是 hooks 运行的前提，T369 没有让任何 hook 实际运行。升级为 enforced 之前须实测：hook payload 中的会话字段（`session_id`）与 MCP `_meta.threadId` 是同一个线程 ID；PreToolUse 对 `apply_patch` 与 shell 返回拒绝时 Codex 确实不执行、理由回到模型；SessionStart / UserPromptSubmit 的注入格式；Stop 阻止一次的行为；hook 出错与超时时的失败方式。
- block list（CC008 的 CC-B*）：Codex 的编辑工具为 `apply_patch`（补丁头含路径），命令工具为 shell；PreToolUse 的 matcher 与路径解析按 T277 对 Copilot 的同样做法。`permissionRequest` hook 可直接批准已把关的动作（合并命令），替代 Claude 的 auto 模式规则 [推断]。
- 定时：heartbeat 自动化在目标线程中按 `rrule` 运行，提示带 `<scheduled-task>` 标记的要求（CC-B8）改为在自动化的 prompt 中带标记 [推断]。

此处原有的内容已移到独立文档：[CX018 Codex 上 worker 的聚合显示与 workdeck](CX018-workdeck-aggregation.md)。

## 5. 评审器：Copilot 的 Grok 与 MAI

已有的 `copilot-cli` 评审器（CP004）只需把 `roles.reviewer.model` 设为 `grok-4.7` 或 `mai-code-2`。T369 用 `python tools/live.py reviewer --reviewer copilot-cli --model copilot-cli=<模型>` 在固定样例上各做了一次全量与一次增量评审 [实测]：两种模型都在 `tsw reviewer models` 的列表中，输出满足契约，`--resume` 续用同一会话，执行目录前后不变，`assistant.message` 的 `model` 与请求一致。

## 6. 缺口与风险

| 编号 | 缺口 | 影响 | 处理 |
| --- | --- | --- | --- |
| G1 | 本机 Windows 上 Codex 的 `workspace-write` 沙箱初始化失败，shell 命令全部失败 | worker 不能运行 git、测试 | 修复沙箱环境（`codex sandbox` 诊断），或 worker 用 `danger-full-access` 并依赖 tsw hooks 的 block list（须用户决定） |
| G2 | hooks 须用户信任才运行 | 未信任时护栏只是 advisory | 安装流程中提示信任；`whoami` 报告 hooks 是否生效 |
| G3 | direct 线程由 tsw 的进程承载 | 进程结束会中断运行中的一轮 | 常驻承载进程（CX013 §1.2） |
| G4 | delegated 方式没有任意 `cwd`，每次调用要批准 | 派发需要用户参与 | 作为备选；登记项目或 app worktree 接管（同 T277 B1） |
| G5 | 线程在第一轮之前列不出 | 创建结果未知（取得 ID 后、登记前进程退出）时不能按代次找回，DN006 §4.1 的关联标记只部分满足 | 原型立即登记同步返回的 ID、命名失败时随错误交回；正式实现前补恢复手段（CX013 §1.2） |
| G6 | 桌面 app 运行中看不到其他进程新建的线程，重启后才列出（T369 POC，用户实测）；app 持有线程时其他进程不能续用，但 app 会运行 `codex queue` 的消息（实测） | tsw 直接建的 worker 线程要等 app 重启才出现在 app 中 | 由桌面 app 自己建线程（`create_thread`，CX013 §1.1）可避免；或接受重启；投递按 CX018 §1 先续用、遇 active writer 改用队列 |

## 7. 原型（T369）

- `tsw/host/identity.py` 的 `session_from_meta`、`listing_identity` 与 `tsw/host/mcp.py`：按 CX011 解析身份（只在 `TSW_HOST=codex` 时）。
- `tsw/host/codex_threads.py`：CX013 §1.2 的建线程、命名、发一轮、找回与归档；尚未接入派发与配置。
- live 场景 `python tools/live.py --runs-dir <数据目录之外> codex-worker`：隔离数据目录中由脚本扮演主会话（经 `tsw tool run`），Codex 线程中的 GPT 模型经 tsw MCP 作为 worker 调用 `whoami` 与 `progress_note`，另一个在数据目录中的线程解析为主会话；结束时归档线程。
- live 场景 `reviewer` 增加 `--model <评审器>=<模型>`。
