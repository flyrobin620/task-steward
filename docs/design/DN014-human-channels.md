# DN014 人类渠道（P3）

## 1. 渠道接口

```python
class HumanChannel(Protocol):
    def capabilities(self) -> ChannelCaps: ...   # request_response / notify_only、collect: push | poll、execution
    def notify(self, msg: Notice, *, op_id: str) -> Result[Delivery] | Operation: ...
    def request(self, req: InputRequest) -> Result[ChannelHandle] | Operation: ...
    def collect(self, handle: ChannelHandle, since: Cursor) -> Result[list[Response]] | Operation: ...  # poll 渠道
    def cancel(self, handle: ChannelHandle, reason: str) -> Result[None] | Operation: ...
    def verify(self, resp: Response) -> Result[VerifiedSource]: ...   # 答复对应到哪个问题：问题仍待答、回复对应到问题编号（DN008 §9）

@dataclass(frozen=True)
class VerifiedSource:              # DN002 G-USER 的统一证据
    channel: str                   # in-session / main-session / teams-chat / hub-portal / user-cli / status-app（后两者见 DN022）
    principal: str | None          # 可选；不再核实发送者身份（DN008 §9）
    message_ref: str               # 会话消息引用 / Teams 消息 ID / Portal 提交 ID
    text: str                      # 用户原话
    request_id: str | None         # 回答的 InputRequest（验收 / 退回等主动决定可为空）
    target: tuple[str, int, str]   # (任务 ID, revision, 决定类别：answer / accept / reject / approve / change)
    via: str | None = None         # 可选：原话经由的入口：workdeck 或 dashboard，只用于 main-session（DN018 §4、DN026）
```

`InputRequest` 含请求 ID（如 `Q-T241-3`）、触发场合、问题正文、可选项、主会话已作的分析（`DecisionRecord` 摘要）、过期时间、worker 会话的直达链接（如果宿主支持用户直接对话），以及**上下文绑定**：任务 ID、revision、attempt、创建代次、提交周期。

请求生命周期：

| 状态 | 含义 | 进入方式 |
| --- | --- | --- |
| `pending` | 已投递，等待答复 | T11 |
| `resolved` | 第一个通过核实的答复已生效 | T12 |
| `cancelled` | 任务不再需要这个答复 | 任务取消（T25）、依赖失效离开 `waiting_user`（T16）、attempt 被替换、请求过期后用户撤回 |
| `superseded` | 问题因需求变更（revision+1）而过时 | `task.requirement_changed`，只用于不在 `waiting_user` 的任务（受理中的澄清、`done` 的 stale 请求）；等待用户时的变更不作废问题（DN034 §1，T292 之前的账本除外） |

T12 在同一事件中原子检查：请求为 `pending`，且上下文绑定与任务当前的 attempt、代次一致；revision 可以晚于绑定的 revision（等待期间登记了与问题无关的需求变更，问题仍然有效，答复后开启新周期，DN034 §1）。对 `cancelled` / `superseded` / `resolved` 请求的任何答复都只记录为 `input.late_response`，不恢复 worker。

## 2. 渠道实现

层次与命名（T256，用户 2026-11-10）：

- worker 在自己的会话中提问与用户在那里的回复（DN016 §2）是 worker 层的能力，不是 P3 渠道，不受 `plugins.human_channels` 控制；它只取决于会话适配器能否让用户直接对话（`user_direct_chat`）。
- P3 人类渠道（`plugins.human_channels`）只决定主会话把转交来、应由用户决定的问题交给用户的方式：`in-session` 是主会话在自己的会话中直接问，`teams-chat` 是调用 Teams 渠道插件。
- 账本中的渠道值记录答复来自哪个会话，沿用已有记录，不改名：`in-session` 指 worker 会话（`input.escalated`、`input.session_message`、`user_answer` 的 `VerifiedSource`），`main-session` 指主会话（`input.relayed` 的 `channel`、主会话登记的 `VerifiedSource`）。所以经 `in-session` 渠道的转达记为 `channel: main-session`，另记 `plugin: in-session`；`input_relay` 仍接受旧名 `main-session`，与 `in-session` 相同，同样只在 `in-session` 已加载时可用。

| 实现 | 能力 | 发送 | 回收 | 核实 |
| --- | --- | --- | --- | --- |
| （worker 层，不是 P3 渠道） | — | 无需发送：worker 用 `ask_user` 记录后在自己的会话里提问（DN016 §2） | 宿主集成记录用户消息原文（`input.session_message`，Claude Code 见 CC014 §1），worker 用 `user_answer` 引用消息编号登记答复，或用 `requirement_change` 引用消息编号登记需求变更（DN034 §2） | 答复只核对问题仍待答、消息属于该 worker 会话的这个问题；需求变更只核对消息属于该 worker 会话、本任务与当前 revision（G-CHANGE）；注入的其他会话消息不记录（DN008 §9） |
| `in-session` | request_response，push（不支持 notify） | 主会话 `input_relay`（`channel: in-session`）后在自己的会话中直接问用户 | 用户在主会话中答复，主会话用 `input_resolve` 记录（来源渠道 `main-session`） | 只核对问题仍待答、答复对应到问题编号；worker 会话中的原话不能由主会话记录 |
| `teams-chat` | request_response，poll，delegated（本版本不提供 notify） | 主会话 `input_relay` 后，按渠道的 skill 把返回的富文本卡片用宿主的 Teams 工具发到配置的 chat（默认用户本人的自聊），再用 `channel_sent` 登记，例行表随之加入或更新 Teams 例行项 | 例行项的脚本取出 chat 中最近的、用户发送的、以等待中任务 ID 开头的消息，转给主会话（§3） | 只核对问题仍待答、消息能对应到任务 ID 与问题；卡片以 `[TaskSteward]` 开头，不会被当作答复（DN008 §9） |
| `hub-portal` | request_response，notify（Portal 通知卡片），push，direct | tsw 把请求发布到 Hub 门户（问题卡片） | Portal 用户提交答复，经认证回调写回 tsw | Portal 的 owner 认证 + 请求 ID |
| `email-draft` | notify_only | 在邮箱生成草稿（默认不发送，沿用邮件约定） | — | — |

`user-cli` 与 `status-app` 不是请求与答复的渠道：它们记录用户在会话外主动做出的验收、退回与取消，以及长期偏好的记录与撤销（DN022、DN044 §1.2）。用户在 Dashboard 应用中回答问题时，应用不记账，而是把用户的话投递到 worker 会话，由那里的 hook 记录（渠道 `in-session`，DN025）。

多渠道规则：

- 交给人类时按配置 `input.channels` 同时投递到多个渠道；**第一个通过核实的答复生效**，记录后对其他渠道发 `cancel`（Teams 中补发“已在其他渠道答复”）。
- 迟到的第二份答复只记录为 `input.late_response`，不覆盖已生效的答复；内容冲突时由主会话判断是否需要再次确认。
- 超时不是答复；请求过期后只能再次提醒或保持等待。

## 3. Teams 答复的回收与登记

Teams 工具只有宿主中的模型能调用（delegated），回收因此是 poll，由例行表中的 Teams 例行项（DN019 §6）完成。主会话与例行会话都不运行时不回收，问题保持待答；不承诺离线回收。发送与读取用哪个工具由宿主集成决定，发送与读取用同一套工具（Claude Code 用 WorkIQ，见 CC014 §2）。

1. **发送**：主会话 `input_relay`（`channel: teams-chat`）记录 `input.relayed`，返回卡片正文与目标 chat（`input.teams.chat`，默认用户本人的自聊）。卡片以 `[TaskSteward]` 开头，写明任务 ID、问题编号、问题全文、worker 会话链接，以及答复方式：“回复时以任务 ID 开头，例如 `T241 用方案 A`”。卡片按问题内容以富文本发送（T256）：标题、任务、问题、回复方式与 worker 会话链接各自分行，问题保留自己的段落、列表、选项与代码片段；纯文本消息在 Teams 中不显示换行，整张卡片会挤成一行（Q-T253-1、Q-T255-1）。发送的工具与格式写在渠道的 skill 中（Claude Code 见 CC014 §2）。主会话发送后调用 `channel_sent`，登记 chat ID、卡片消息 ID 与发送者（用户本人在 Teams 中的 ID，取自发送结果）；tsw 把该任务 ID 加入这个 chat 的 Teams 例行项的输入列表：每个还有待答问题的 chat 一行（配置的 chat 改了之后，旧 chat 中的问题照样回收）。
2. **回收**：例行项的脚本按 DN019 §6 取出 chat 中从最早一个待答问题的卡片发出起到现在的全部消息中（不限条数，逐页读取）、发送者是用户本人、正文以问题编号或列表中某个任务 ID 开头的消息，排除 tsw 自己发出的消息（按登记的出站消息 ID）与已经转给主会话的消息，对应到它回答的问题，转给主会话。脚本不判断内容。tsw 自己发出的卡片在列出消息时就按 ID 去掉，不读正文；其余消息才读正文；取数结果由宿主集成直接交给 tsw，例行会话不转抄；转出的正文每条最多保留开头一段（`routine.teams_message_chars`），截断的在转发中标明，需要全文的一方按消息 ID 单独读取（DN019 §6，T286）。
3. **登记**：主会话收到转来的消息后按 skill 判断它是否回答了问题。是答复时用 `input_resolve` 登记，来源为 `VerifiedSource`（渠道 `teams-chat`、Teams 消息 ID、消息原文、问题的决定对象），满足 G-USER，经 T12 让 worker 继续，并用消息把答复告诉 worker。不是答复（例如“稍后回复”）时不登记，问题保持待答。问题已答复、取消或过时后才到的消息，按 DN016 §4 记为 `input.late_response`。
4. **移出**：任务的问题不再待答（任何渠道答复、取消、过时）时，tsw 把它的任务 ID 从输入列表中移除；列表为空时这一行停用，下次有 Teams 转达时重新启用。

只有以问题编号或等待中任务 ID 开头的消息才会被转出，用户平时在 chat 里记的笔记不会；tsw 自己发的卡片以 `[TaskSteward]` 开头，并且按出站消息 ID 排除（DN008 §9 第 5 条）。本版本不发提醒，也不补发“已在其他渠道答复”，不经 Teams 发决定摘要（`notify`）；`input.teams_poll` 保留但不再起作用，回收间隔就是例行表的运行间隔。

如果用户为 Graph 配置了独立的后台凭据，`teams-graph` 实现可以改为 direct，由 tsw 进程直接执行同一个例行项；规则不变。

## 4. Hub Portal

使用自建的远程会话中枢（`remote-hub`）时，它的网页门户可以承载问题卡片（门户经身份认证、按 owner 隔离）：

1. `request`：调用门户的接口发布问题卡片，卡片显示任务、问题、主会话的分析、可选项和 worker 会话链接；
2. 用户在 Portal 回答，插件端点校验 owner 与请求 ID 后，写入 tsw 的 `input_response` 接口（direct，push）；
3. tsw 核实后记录答复并唤醒主会话；
4. `cancel`：把卡片标为已在其他渠道答复。
