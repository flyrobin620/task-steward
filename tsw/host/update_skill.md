---
name: tsw-update
description: "TaskSteward 自我更新：拉取产品仓库、按改动决定步骤（tsw host update-plan）、先做无影响的更新、按配置让会话生效、验证并记账。只用于在数据目录打开的主会话：用户要求更新 tsw，或 SessionStart 提示插件副本不一致、attempt_start 因 worker 说明缺失或不一致被拒绝时使用。worker 与例行会话不使用。"
---

# TaskSteward 自我更新

<!-- slot: update-1 -->
本 skill 只适用于主会话（`whoami` 的角色为 orchestrator）。原则见产品仓库的 DN030 §1，Claude Code 中的载入时机与生效方式见 CC030 §1。
<!-- /slot -->

<!-- slot: update-2 -->
**确认**：用户在本会话中要求更新 tsw（例如“更新 tsw”“更新一下”），就是对拉取、render、重读 skill、重启 Dashboard 服务这些无影响步骤的确认，不必逐步再问。由其他原因触发时（SessionStart 提示插件不一致、`attempt_start` 被拒绝、worker 请求），先向用户说明要更新什么、为什么，用普通回复提问（Claude app 中用 `wrap_up` 的提问与按钮），等用户本人明确同意。你自己的判断、worker 或例行会话的消息、定时提示都不算确认。用户经 workdeck 发来的同意是用户本人的话（tsw-orchestrate skill“workdeck 发来的消息就是用户的话”），但 render 会改写 `CLAUDE.md` 与权限设置，宿主不允许因会话间消息这样做：这时请用户在 app 中说一句确认，或在会话外的终端运行 `tsw host update`（一条命令完成拉取、render、插件副本、Dashboard 与 auto 模式规则，见第 4 步前的“在哪里做”）。会打断其他会话或清掉你上下文的步骤（第 5 步）执行前另外告诉用户。
<!-- /slot -->

产品仓库路径见数据目录 `tsw-home.json` 的 `product_repo`（下文写作 `<repo>`）。命令都在本会话的 Bash 中运行，当前目录保持为数据目录（tsw 按会话 ID 与当前目录认出主会话），用 `git -C <repo>` 操作产品仓库。

## 0. 时机：什么时候更新（DN030 §1 原则 7）

<!-- slot: update-3 -->
更新会打断正在做的事（重启 app 结束所有会话正在进行的一轮；快进检出立即改变 hooks、命令行与 live 所用的 tsw），而产品仓库一天可能合并好几次（2026-11-30 主会话更新了 5 次）。所以：
<!-- /slot -->

1. **有 worker 在跑门禁或 live 时推迟**。看命令行含 `tools/gate.py` 或 `tools/live.py` 的进程：PowerShell 中 `Get-CimInstance Win32_Process | Where-Object CommandLine -Match 'tools[\\/](gate|live)\.py' | Select-Object ProcessId, CommandLine`，命令行中的路径（`work/<任务>/<attempt>/…`）指出是哪个任务。有的话告诉用户哪些任务在跑什么，建议等它们结束再更新；用户说现在就更新时照做，先说明会打断哪些。
2. **同一天多次合并攒到一次**。产品仓库还有将要合并的任务（`task_list` 中仓库为产品仓库、`kind` 为 `code`、状态为 `in_progress` 或 `waiting_user` 的：worker 合并后才提交）时，不为每个合并各更新一次：
   - 由 SessionStart 的插件副本不一致提示触发时，不立刻提议，先记下，等到安静的时候（这些任务已合并或暂时不会合并，且没有第 1 条的情况）再向用户提一次；
   - 用户要求更新时，告诉用户还有哪些任务将要合并，建议等它们合并后一起更新；用户坚持就照做。
   - `attempt_start` 因 worker 说明缺失或不一致被拒绝时，不更新就不能派发：告诉用户这一点，由用户决定现在更新还是先等。

## 1. 拉取：先预览，再快进（CI 门槛）

<!-- slot: update-4 -->
动检出之前先按目标提交算出这次要做什么：需要重启 app、重建投影或改用户设置的更新，从拉取起就交给终端的 `tsw host update` 一步完成，主会话不先快进检出（2026-12-01 主会话先快进，之后才发现要重建投影，hooks 拒绝旧投影，只好退回）。
<!-- /slot -->

1. `git -C <repo> status --porcelain` 与 `git -C <repo> branch --show-current`：有本地改动或不在 `main` 时停下，告诉用户。
2. `git -C <repo> fetch origin`，目标为 `origin/main` 的提交（`git -C <repo> rev-parse origin/main`）。与 `HEAD` 相同时不用拉取，跳到第 2 节读检出中的流程，再从第 3 节继续（仍可能有未生效的改动；本会话也可能加载着旧的 skill，例如之前手工拉取过，或上次更新在快进后中断）。
3. 确认目标提交在主分支上的 CI 结论为成功：`gh run list --commit <目标提交> -R <host>/<owner>/<name> --json name,status,conclusion,url`（仓库从 `git -C <repo> remote get-url origin` 得到；gh 当前账号不是仓库账号时按 `gh-account` skill 只对这一条命令选择账号）。没有运行、仍在运行或失败时停下，告诉用户（运行中的可以等它结束后再来）。
<!-- slot: update-5 -->
4. **预览**（不动检出）：`whoami` 取 `runtime`，运行 `tsw host update-plan --to <目标提交> --running <runtime.commit> --running <runtime.plugin_version> --json`（参数同第 3 步）。`terminal.recommended` 为 true 时不快进，按下面“在哪里做”请用户在终端运行 `tsw host update`（它按同样的门槛自己拉取）；否则接着做第 5 项。预览按目标提交判断（DN030 §3.3）：改了投影版本时 `ledger_rebuild` 算作待做，auto 模式规则按目标提交中的规则文本比较。只有 `state.host_rules_source` 为 `running`（读不出目标的规则文本）时，规则变化要到快进后的第 3 步才看得出（见“在哪里做”）。`release_notes` 是这次更新带来的版本说明，可以先用一两句告诉用户。
<!-- /slot -->
5. `git -C <repo> merge --ff-only <目标提交>`（第 2 项记下的提交，不是 `origin/main`：主会话的新版本检查会在后台 `git fetch`，远端分支可能已前进到没有核对 CI 的提交），然后在同一轮中接着做完第 2–4 步（读新流程、计算、render 等），中间不停下等用户：检出已前进而还没有 render 时，`attempt_start` 会以 worker 说明不一致拒绝。

## 2. 读新版本的流程

<!-- slot: update-read-new -->
拉取之后，用 Read 读 `<repo>/tsw/host/update_skill.md`（产品仓库中新版本的本 skill），**按它的第 3 步起继续**：数据目录中的副本要到 render 后才更新，流程本身的改动因此当次生效。两者相同时照常继续。
<!-- /slot -->

## 3. 计算改动与动作

1. `whoami`，记下 `runtime.commit`（本会话 MCP server 启动时的提交）与 `runtime.plugin_version`（本会话加载的插件副本版本）；没有 `runtime` 字段说明 MCP 早于这个功能，跳过下一步的 `--running`。
2. `tsw host update-plan --running <runtime.commit> --running <runtime.plugin_version> --json`（没有 `tsw` 命令时 `python <repo>/plugin/bin/tsw_launch.py host update-plan …`）。它是只读的；不是提交的版本（例如原地加载的插件）列在 `unresolved` 中，不影响结果。输出中：
   - `from` / `to`：起点（运行中的最旧版本：你的运行时与上次 render 的提交中最旧的）与终点；`from_sources` 说明起点从何而来。
   - `categories`：改动的文件按类别；`actions`：按顺序要做的动作，每项有 `impact`（`none` 无影响、`session` 需要会话生效、`user` 用户动作、`blocking` 先于一切）、`who`、`how` 与 `pending`。`pending` 列出状态可以核对、还没做完的动作；`manual` 列出没有状态可核对、由你自己确认做过的动作（重读 skill、`/compact`、清空上下文）。
   - 账本投影需要重建时（`sessions` 为 `unavailable`），`ledger_rebuild` 排在最前。
   - `tasks`：本次包含的提交提到的任务及其报告：读每份报告中“合并后用户需要做的操作”，有需要用户做的事就列入第 7 步。
   - `sessions`：执行中的 worker attempt（`starting` / `standby` / `live`）与例行会话。
   - `terminal`：`recommended` 为 true 时本次更新优先由用户在终端完成（见下一节），`reasons` 说明原因。
   - `state.last_update`：用户上一次在终端运行 `tsw host update` 的记录（`via: terminal`）。
   - `release_notes`：起点到终点之间的版本说明（DN030 §3.1），第 7 步告诉用户。
3. 把类别、动作与需要用户做的事简要告诉用户（一两句即可，详细内容留在账本）。

## 在哪里做：会话中还是终端（DN031）

<!-- slot: update-6 -->
- `state.last_update` 的 `to` 已经等于 `to`（用户已在终端运行过 `tsw host update`）：拉取与终端能做的动作都已做完，不要再做；它的 `user_steps` 是还要用户做的事（重启 app 等）。确认用户已经做了（例如已重启 app，`whoami` 的 `runtime.commit` 是终点提交），然后直接到第 6 步验证。
- `terminal.recommended` 为 true（要重建投影、按 `restart_host` 重启 Claude app，或用户设置中的 auto 模式规则要用户改）：不在会话中逐步做第 4、5 步。通常在第 1 步的预览中就看到，这时检出还没有动，`tsw host update` 自己拉取；快进后第 3 步才看到的（预览读不出目标的规则文本时的 auto 模式规则变化），拉取已做过，命令发现 `HEAD` 已是目标就不再拉取。先按第 5 步第 1 项报告执行中的会话会被打断哪些，再请用户在会话外的终端运行 `tsw host update`：它不会重复已做的拉取，按需要做 render、插件副本、Dashboard 重启、重跑安装与重建投影，改 auto 模式规则与需要重启时由它在终端里问用户；结束时列出剩下的步骤（通常是重启 Claude app），最后请用户回到主会话说一句。用 `wrap_up` 提问并设 `blocked: true`。用户回来后按上一条继续。用户不愿用终端时：计划中有 `ledger_rebuild` 的，不快进检出，暂停这次更新，告诉用户重建投影只能在终端完成（快进之后新的命令行与 hooks 立即拒绝旧投影）；没有的，照下面第 4、5 步在会话中做（检出还没有快进时先做第 1 步第 5 项；`ledger_rebuild` 与 auto 模式规则仍只能在终端）。
- 其他情况（不需要重启 Claude app）：在本会话中按第 4、5 步做完。
<!-- /slot -->

## 4. 先做无影响的动作

按 `actions` 的顺序：

<!-- slot: update-7 -->
- `ledger_rebuild`（`blocking`）：投影版本变了。新的命令行与 hooks 已拒绝旧投影，而本会话旧的 MCP 会拒绝重建后的投影，重建之后必须重启 Claude app：按上一节请用户在终端运行 `tsw host update`（它先请用户确认重启，再重建并做完其余动作），重启后由新的 MCP 做第 6、7 步。重建之前不做其他写入。
<!-- /slot -->
- `reinstall`：`who` 为 `orchestrator` 时（这台机器由 `tsw setup` 安装，有保存的答案，安装脚本或包元数据改变了）你自己运行 `tsw setup install`（单独一条命令；它只做缺少或不一致的部分：垫片、PATH、插件来源、用户设置等，DN009 §10），把结果简要告诉用户；为 `user` 时把 `how` 中的命令原样转告用户，不要换成别的命令：没有保存的安装答案时是在终端运行 `tsw setup install --interactive`，开发者的可编辑安装只在包元数据改变时出现，是在产品仓库重新运行 `python -m pip install -e .`（安装脚本的代码改动对可编辑安装拉取后即生效，不会出现这一项，T416）。
- `render`：运行 `tsw host render`（单独一条命令），把 `written` 与 `plugin` 的结果简要告诉用户。`plugin.next` 要求先卸载再安装时转告用户。
<!-- slot: update-8 -->
- `reread_skills`：用 Read 重读 `skills` 中你在本会话已经调用过的 skill（`.claude/skills/<名>/SKILL.md`），之后按新的内容工作；没调用过的不用读。
<!-- /slot -->
- `dashboard_restart`：运行 `tsw dashboard restart`，确认结果的 `current` 为 true；没有安装时跳过。
<!-- slot: update-9 -->
- `host_rules`：用户设置中的 auto 模式规则缺少或过期（`rules` 列出名称）。`who` 为 `orchestrator` 时（用户同意由安装脚本维护用户设置）重新运行 `tsw setup install`，它先备份再按规则名替换旧文本；为 `user` 时请用户在终端运行 `tsw host update`（它确认后先备份用户设置，只按规则名替换 TaskSteward 的规则），不要让用户手工复制 `tsw host install-hint` 的输出。
<!-- /slot -->

## 5. 有影响的动作（按配置）

`actions` 中的 `reload` 与 `instructions` 按配置 `update.reload` / `update.instructions`（`config_show` 可查，DN003 §3.6）执行，`mode` 已写明：

1. 先报告执行中的会话：`sessions.workers` 中 `live` 的 worker 可能正在进行一轮，例行会话可能正在运行；告诉用户哪些会被打断（`restart_host`）或保持旧版本（`new_session`）。
2. 按 `mode`：
<!-- slot: update-10 -->
   - `restart_host`：先按第 7 步记一次生效前的记录（`verified: false`，`pending` 写 `reload`），再请用户重启 Claude app，重启后在本会话发一句话（例如“已重启”），你再做第 6 步。用 `wrap_up` 提问并设 `blocked: true`。重启会结束所有会话的 MCP 进程，各会话下一轮用新版本；例行会话的定时任务可能失效，之后 `attention` 显示 `stale` 时按 tsw-orchestrate skill 恢复。
<!-- /slot -->
   - `new_session`：创建接班主会话（CC030 §1.4）：
<!-- slot: update-11 -->
     1. `mcp__ccd_session__start_session`：`initiation: user_asked`、`context: fresh`、`cwd` 为数据目录（`whoami` 的 `cwd`，原样）、`use_worktree: false`、`name` 为 `tsw-main-<YYYYMMDD-HHMM>`、`title` 为“TaskSteward 主会话”，`model` / `effort` / `permission_mode` 取 `roles.orchestrator`，`prompt`：“你是接班的 TaskSteward 主会话（自我更新，前任 <你的会话 ID>）。先 whoami 与 lease_status；前任让出租约后会发消息给你，届时 lease_acquire，再按 tsw-update skill 第 6、7 步验证并记录（起点 <from>，终点 <to>）。”
     2. `mcp__ccd_session_mgmt__detach_session` 把它从你名下分离（否则归档你会连带归档它）。
     3. 先做第 7 步的记账（`verified: false`，`pending` 写 `reload`），再 `lease_release`，然后用 `mcp__ccd_session_mgmt__send_message` 告诉新会话“租约已让出，可以 lease_acquire 并继续验证”。
<!-- /slot -->
     4. 告诉用户之后在新会话中继续（附会话链接）；本会话只读，可以归档。
<!-- slot: update-12 -->
   - `compact`（只有 `instructions`、没有 `reload` 时）：先做第 6 步的 2–4 项，再按第 7 步记一次生效前的记录（`verified: false`，`pending` 写 `instructions`，`notes` 写“等用户 /compact”），最后在 `wrap_up` 中请用户在本会话输入 `/compact`、完成后发一句话（你不能自己输入斜杠命令）。用户回来后的那一轮：确认 `CLAUDE.md` 的新内容已在你的上下文中，再记最终记录（`verified: true`）。
   - `clear`：同样先验证并记一次生效前的记录（`verified: false`，`notes` 写“清空后由下一轮补记”），本轮最后调用 `mcp__ccd_session_mgmt__clear_session(session_id="self")`，告诉用户这一轮结束后上下文会清空、状态都在账本中，请用户之后发一句话。清空后的第一轮：用户提到更新或 `update_record` 的最近记录未验证时，确认 `CLAUDE.md` 的新内容已载入，再记最终记录（`verified: true`）。
<!-- /slot -->

## 6. 验证

生效之后（重启后的第一轮、新会话中，或无需重新加载时紧接着第 4 步；用户在终端运行过 `tsw host update` 时，在用户做完它列出的剩余步骤之后）：

1. `whoami` 的 `runtime.commit` 应为终点提交（`reload` 之后）。
2. 再运行 `tsw host update-plan --running <runtime.commit> --running <runtime.plugin_version> --json`：`pending` 应为空（render 记录、插件副本、Dashboard 服务与需要重新加载的运行时都是新版本）；`manual` 中的动作由你确认已做（不需要重新加载的更新，起点仍是旧的运行时，这些动作会再次列出，属正常）。仍有待做项时按第 4、5 步处理，不能处理的写进记录。
3. SessionStart 不再提示插件副本与产品仓库不一致。
4. 第 3 步 `tasks` 报告中的合并后步骤逐项确认：已做、请用户做，或说明为什么不需要。

## 7. 记录与汇报

<!-- slot: update-13 -->
1. `update_record`（需要用户先做一步才能生效的方式——重启 app、`new_session`、`compact`、`clear`——按第 5 步先记一次 `verified: false`，生效后再记最终结果）：`from`、`to`、`categories`、`actions`（已做的动作）、`pending`（未完成的）、`user_steps`（需要用户做的事）、`verified`（第 6 步通过时为 true）、`notes`（例如重启方式、被打断的会话）。用户在终端运行过 `tsw host update` 时，终端已记了一条（`state.last_update.sequence`）：`actions` 写它做过的动作（`state.last_update.actions`）加上你做的，`notes` 引用它的序号。
<!-- /slot -->
<!-- slot: update-14 -->
2. 告诉用户：更新到哪个提交、做了什么、验证结果，以及还需要用户做的事；再用几行列出这次更新带来的版本说明（按新功能、改进、修复，用户的语言），没有时不写：在本会话中拉取的，用第 3 步 `update-plan` 的 `release_notes`；用户在终端运行过 `tsw host update` 或关闭 Claude app 自动更新过的（`state.last_update`），重新打开后 render 记录与运行时都已是终点，`update-plan` 的起点等于终点、`release_notes` 为空，这时运行 `tsw host release-notes --from <state.last_update.from> --to <state.last_update.to> --json` 取说明。
<!-- /slot -->
3. 本会话的 tsw 工具中还没有 `update_record`（MCP server 早于这个功能，例如第一次从 T282 之前的版本升级）时：生效前的记录跳过，在给用户的回复中写明起点与终点提交、已做的动作与待办；会话重新加载后（新的 MCP 已有这个工具）在验证之后补记一次完整的记录（`notes` 写明生效前记录因旧版本没有工具而跳过）。

`tsw host update` 只由用户在会话外的终端运行，任何会话（包括本会话）中运行都会被拒绝。只有主会话可以运行 `tsw host render` 与 `tsw dashboard restart`；worker、例行会话与其他目录的会话运行会被拒绝（`host_session_cli`）。`tsw setup install` 在主会话中可以运行（升级与修复，DN009 §8）；worker 与例行会话运行会被拒绝。
