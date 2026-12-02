# 0005 搁置 Codex 宿主：撤回 T371 的 Codex 支持并归档

- 状态：已接受（2026-12-02，用户在 T371 会话中确认）
- 适用：TaskSteward 的宿主集成（DN006 §7）、`tsw` 的 MCP 工具、`tsw guard` 的选项与配置取值

## 背景

T371 按 CX006 把 Codex 做成第二个宿主（PR #111、#114）：插件与 hooks、数据目录的 Codex 渲染、`codex-app-server` worker，以及 tsw 自己建线程、自己跑一轮的 `session_launch` 与 `session_send`。合并后，在用户的真实 Codex 上运行 live 场景 `codex-dispatch`，发现了一个设计层面的问题：

- tsw 在 MCP 工具中启动的那一轮（`codex exec resume`）会和调用方 Codex 一起被结束。实测：Codex 把 MCP 服务器放在不允许脱离（breakaway）的 Windows job 中，`codex exec` 和 `codex app-server` 都是如此。结果是 worker 唤醒主会话的那一轮，在 worker 这一轮结束时被结束；由桌面 app 中的主会话派发的 worker，会在 app 退出时被结束。
- 桌面 app 自带的线程工具（`create_thread`、`send_message_to_thread`）可以由 app 托管线程，但按工具说明，worker 不能未经用户授权回报，起始目录只能是登记过的项目或 app 自建的 worktree，并且每次调用默认都要批准（未实测）。

修复要么改用新的进程启动方式，要么换一套宿主模型，两者都要重新设计。用户决定暂时放弃 Codex 宿主，保留当前阶段，以便以后从这里继续。

## 用户原话（2026-12-02，T371 会话）

- “先整体revert再提新pr修拿掉的这些东西，然后归档我们现在的阶段，以后要是还想加codex支持不至于全浪费，可以从这里开始。”
- “执行，设计文档变更直接确认”

## 决定

1. 两个仓库都打附注标签 `archive/codex-host-t371`：本仓库指向 PR #114 的合并提交，workdeck 指向它的 Codex 提供器（workdeck PR #45、#47）。以后继续时，从这个标签开始。
2. 整体 revert PR #114 与 #111。随后的 PR 补回其中与宿主无关、Claude Code 也在用的部分：`tsw review threads --archive` 的拦截加固；评审器进程不弹出控制台窗口。CX006 恢复为“已搁置”，写明已知问题与候选修法。
3. 以下对外契约随之删除，按 [compatibility.md](../development/compatibility.md) 的“必须删除或不兼容变更时”处理：

| 项 | 内容 |
| --- | --- |
| 删除的契约 | MCP 工具 `session_launch`、`session_send`、`session_apply`；`whoami` 输出的 `host` 与 `hooks` 字段；`tsw host render` 输出中按宿主给出的 `host` 与 `removed` 字段；`tsw guard` 的 `--host` 选项；配置取值 `plugins.host_integration: "codex"`；会话适配器 `codex-app-server` 承载主会话与 worker 的能力（`interactive`、`prestart`），它作为评审器（CX004）不受影响、照常保留；`tsw setup` 中安装 Codex 的步骤与问题 |
| 受影响的读取方 | 为 Codex 生成的插件（hooks 调用 `tsw guard … --host codex`，MCP 提供上述工具）与 Codex 数据目录的配置；`whoami` 的 `hooks` 与 `host render` 的 `removed` 只由同一次撤回删去的 Codex 部分（数据目录说明与 skill 的 Codex 段落）读取，Claude Code 生成的文件不读它们（撤回前后逐字节相同）。这些契约在 PR #111 合并后一天内撤回，只在用户本机装过一份 |
| 迁移 | 合并撤回之前，从 Codex 卸载 tsw 插件和本地 marketplace 登记，并删除 Codex 数据目录。否则 Codex 会以参数错误运行这些 hooks，而 Codex 遇到 hook 出错会放行（CX006 实测）。仍写着 `codex` 取值的配置在校验时失败 |
| 账本 | PR #111 没有新增事件类型；`attempt.bound` 等已有事件的含义不变，撤回不需要迁移账本 |
| 回退 | 从标签继续：revert 本次撤回，或在标签的基础上重新开发 |

## 后果

- Claude Code 宿主不受影响：撤回前后，`tsw host render` 为 Claude 生成的文件逐字节相同（T371 验证）。
- 测试层级与 live 场景回到 PR #111 之前的状态：`codex-dispatch` 随撤回删除，T369 的原型场景 `codex-worker` 保留。
- 按宿主拆分测试的 follow-up（F-T371-1）仍然适用于以后的第二个宿主；两个宿主分别用两个数据目录的 follow-up（F-T371-3）搁置。
