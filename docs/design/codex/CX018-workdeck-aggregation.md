# CX018 Codex 上 worker 的聚合显示与 workdeck

Codex 没有父子会话，tsw 也不依赖它：**谁是哪个任务的 worker、谁是主会话，只由账本决定**（`attempts.session_ref`、调度租约的持有者），宿主中的分组与门户中的树都是账本的投影。这对 Claude Code 也成立（主会话交接后 worker 仍挂在原主会话下，DN010 §4），Codex 只是没有可用的宿主关系。

| 显示位置 | 做法 |
| --- | --- |
| Codex 桌面 app 侧栏 | 主会话建一个分组“TaskSteward”（`threadSection/create` 或 `create_sidebar_section`，每个数据目录一个），worker 线程创建后移入（`thread/section/move`）；主会话线程置顶。标题沿用 DN037：`[待命] <基准>`、`<基准>`、`[已验收] <基准>`、`[已取消] <基准>`，基准含任务 ID。归档按 `sessions.archive_on_accept` / `archive_on_archive` |
| Dashboard | 不变：本来就按任务与 attempt 显示会话，会话链接需要 Codex 的打开方式（桌面 app 的深链接未找到，先显示线程 ID 与 `codex resume <id>`） |
| workdeck 门户 | 见 §1 |

## 1. workdeck 需要做什么

workdeck 现在有 Claude Code 与 Copilot 两个会话提供器（workdeck DN003、DN015），tsw 通过 `POST /workdeck/labels` 给会话加标签（DN018 §2，T297）。与 Claude Code 保持一致需要：

1. **Codex 会话提供器**（workdeck 的新模块 `src/providers/codex/`，按 DN015 的结构）：
   - 列表：只读复制 `~/.codex/state_5.sqlite`（`threads`：`id`、`name`/`title`、`cwd`、`archived`、`source`、`thread_section_id`、`updated_at`；`thread_spawn_edges` 给原生子代理），项目按 `cwd` 的 git 根归并，与 Claude Code、Copilot 的同一目录合为同一项目；
   - 对话：跟读线程的 rollout JSONL（`threads.rollout_path`），与 Claude transcript 同样按字节偏移；
   - 发消息（T369 POC 已实现于 workdeck 分支 `poc/t369-codex-provider`）：先运行 `codex exec resume <id> -` 在独立进程中跑一轮；线程被 Codex app 持有（active writer）时改用 `codex queue --thread <id> --message <文本>`，由 app 作为下一轮运行（两条都已实测）；
   - 标题与归档：`codex archive`、app-server `thread/name/set`；
   - 提问卡片：Codex 的 `request_user_input` 与 tsw 的 `ask_user`。tsw 的问题在账本中，门户答复作为用户消息投递，由 worker 用 `user_answer` 登记（与 Copilot 相同）。
2. **树由 tsw 给出**：标签接口的响应加一个可选字段 `parent`（会话 ID），规则只有一条（DN013 §5）：worker 会话的逻辑父会话是当前持租主会话；没有持租者时是最近一次让出租约的主会话；从未有人持租时是启动它的主会话。tsw 给了 `parent` 的会话，workdeck 一律按它挂树，宿主自己的父子关系只用于 tsw 没有标注的会话（宿主关系与之不同时，在会话详情中注明宿主中的父会话）。这是接口的只增改动（workdeck DN009）。例：主会话 A 派发了 worker W，之后把租约交给主会话 B：

   | 宿主 | 宿主中的关系 | 门户中 W 挂在 |
   | --- | --- | --- |
   | Claude Code | W 是 A 的侧栏子会话（不能改） | B（详情注明宿主中的父会话为 A） |
   | Copilot app | `creator_session_id` = A | B（同上） |
   | Codex | 没有 | B |

   A 让出后 B 尚未领取时，W 挂在 A 下。
3. **消息的来源**：经 `codex queue` 投递的消息在线程中是普通用户消息，没有来源标记 [推断]；tsw 的 UserPromptSubmit hook 无法区分门户消息与用户在 app 中输入的消息，按 DN018 §4 二者都是用户的话，无需区分。
