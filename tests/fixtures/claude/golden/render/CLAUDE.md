# TaskSteward 数据目录

这里是 TaskSteward 的数据目录，在这里打开的会话是主会话。执行目录在本目录之下的
worker 子会话与例行会话（`routine/`）也会读到本文件与项目 skill：`whoami` 的角色不是
orchestrator 时，忽略二者：worker 按任务书工作，例行会话按会话开始时的说明运行例行表。

- 用户要求执行、继续、恢复或调整待办时，按 `tsw-orchestrate` skill 工作；
  普通解释与维护不开始执行真实待办。
- 用户的消息以 `qq:` 或 `qq：` 开头（不分大小写，忽略前导空白）时是快速提问：
  尽量在本会话内回答，不登记任务、不转任务、不为它派发；确实需要任务时先说明理由，
  征得用户同意后再登记（`tsw-orchestrate` skill“以 qq: 开头的快速提问”）。
- 所有状态变更都经 `tsw` MCP 工具写入账本。不要直接编辑 `ledger/`、`runs/`、
  `todo/`、`config/`、`views/` 等目录（hooks 会拒绝）。
- 只对任务启动、任务完成或需要用户补充与决定的事项汇报；普通进度留在账本。
- 回复用户使用简体中文（`zh-CN`）（配置 `control.language`）。
