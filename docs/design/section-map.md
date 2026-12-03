# 设计文档章节对照表

T401（2026-12）把设计文档按 feature 拆分并重新编号。本表列出拆分前每一节、附录与 DN006 §8.10 的每个条目在拆分后的位置，供查阅账本历史与旧报告中的旧编号；仓库中的引用已全部改写为新位置。

DN006 §8.10 整节（不带条目名）的旧引用在改写时按上下文（任务编号、说到的条目、所在文件）逐处对应到条目所在的文档；§8.10 的引言（终端命令与可信来源）现在是 [DN021](DN021-user-direct-operations.md)，看不出条目的对应到 [DN022](DN022-dashboard.md)。

| 旧位置 | 旧标题 | 新位置 |
| --- | --- | --- |
| DN001 §1 | 背景 | [DN001 §1](DN001-architecture.md) |
| DN001 §2 | 目标与非目标 | [DN001 §2](DN001-architecture.md) |
| DN001 §3 | 术语 | [DN001 §3](DN001-architecture.md) |
| DN001 §4 | 总体架构 | [DN001 §4](DN001-architecture.md) |
| DN001 §5 | 角色与职责 | [DN001 §5](DN001-architecture.md) |
| DN001 §6 | 会话模型 | [DN010](DN010-session-model.md) |
| DN001 §6.1 | 主会话 | [DN010 §1](DN010-session-model.md) |
| DN001 §6.2 | worker 子会话的创建 | [DN010 §2](DN010-session-model.md) |
| DN001 §6.3 | 平台约束与派发策略 | [DN010 §3](DN010-session-model.md) |
| DN001 §6.4 | 调度租约 | [DN010 §4](DN010-session-model.md) |
| DN001 §6.5 | 用户直接与 worker 对话 | [DN010 §5](DN010-session-model.md) |
| DN001 §6.6 | 子代理的使用边界 | [DN010 §6](DN010-session-model.md) |
| DN001 §7 | 工具面 | [DN011](DN011-roles-and-tools.md) |
| DN001 §7.1 | 角色解析 | [DN011 §1](DN011-roles-and-tools.md) |
| DN001 §7.2 | 按角色的 MCP 工具 | [DN011 §2](DN011-roles-and-tools.md) |
| DN001 §7.2a | 状态机工具（v1 实现） | [DN011 §2.1](DN011-roles-and-tools.md) |
| DN001 §7.3 | 宿主集成的检查点 | [DN011 §3](DN011-roles-and-tools.md) |
| DN001 §8 | 数据与存储 | [DN001 §6](DN001-architecture.md) |
| DN001 §8.1 | 数据目录布局 | [DN001 §6.1](DN001-architecture.md) |
| DN001 §8.2 | 事件格式 | [DN001 §6.2](DN001-architecture.md) |
| DN001 §8.3 | runs 目录 | [DN001 §6.3](DN001-architecture.md) |
| DN001 §9 | 端到端流程 | [DN001 §7](DN001-architecture.md) |
| DN001 §10 | 与 orchestrator-agent 的对比 | [DN001 §8](DN001-architecture.md) |
| DN001 §11 | 关键决策 | [DN001 §9](DN001-architecture.md) |
| DN001 §12 | 平台假设的 PoC 结果 | [DN001 §10](DN001-architecture.md) |
| DN001 §13 | 文档索引 | [DN001 §11](DN001-architecture.md) |
| DN002 §1 | 状态划分原则 | [DN002 §1](DN002-task-state-machine.md) |
| DN002 §2 | 状态定义 | [DN002 §2](DN002-task-state-machine.md) |
| DN002 §3 | 状态机 | [DN002 §3](DN002-task-state-machine.md) |
| DN002 §3.1 | 状态图 | [DN002 §3.1](DN002-task-state-machine.md) |
| DN002 §3.2 | 迁移表 | [DN002 §3.2](DN002-task-state-machine.md) |
| DN002 §3.3 | 执行中的 worker 内部子状态 | [DN002 §3.3](DN002-task-state-machine.md) |
| DN002 §3.3a | 主会话判断 | [DN002 §3.4](DN002-task-state-machine.md) |
| DN002 §3.4 | 导入映射（不在状态图中） | [DN002 §3.5](DN002-task-state-machine.md) |
| DN002 §3.5 | worker 的合并与交付闭环 | [DN002 §3.6](DN002-task-state-machine.md) |
| DN002 §4 | 守卫条件 | [DN002 §4](DN002-task-state-machine.md) |
| DN002 §5 | 跨状态规则 | [DN002 §5](DN002-task-state-machine.md) |
| DN002 §5.1 | 需求变更 | [DN034 §1](DN034-requirement-change.md) |
| DN002 §5.1a | worker 登记会话中的需求变更 | [DN034 §2](DN034-requirement-change.md) |
| DN002 §5.2 | 依赖失效 | [DN002 §5.1](DN002-task-state-machine.md) |
| DN002 §5.3 | 恢复分支选择 | [DN002 §5.2](DN002-task-state-machine.md) |
| DN002 §5.4 | 迟到的会话创建 | [DN002 §5.3](DN002-task-state-machine.md) |
| DN002 §5.5 | R-ATTEMPT：重新派发时的 attempt 规则 | [DN002 §5.4](DN002-task-state-machine.md) |
| DN002 §5.6 | 预启动 | [DN035](DN035-pre-start.md) |
| DN002 §5.7 | follow-up：任务之后要做的事 | [DN036 §1](DN036-follow-up.md) |
| DN002 §5.8 | worker 会话的标题与归档 | [DN037](DN037-worker-session-titles.md) |
| DN002 §5.9 | 备用会话池（T363） | [DN038](DN038-spare-session-pool.md) |
| DN002 §5.10 | 一个任务的多个仓库（T381） | [DN039 §1](DN039-multiple-repositories.md) |
| DN002 §5.11 | 每个仓库同时执行的 code 任务上限（T392） | [DN040](DN040-repo-code-task-cap.md) |
| DN002 §6 | attempt 阶段（属性） | [DN002 §6](DN002-task-state-machine.md) |
| DN002 §7 | 事件类型 | [DN002 §7](DN002-task-state-machine.md) |
| DN002 §8 | 不变量 | [DN002 §8](DN002-task-state-machine.md) |
| DN002 §9 | 异常与恢复 | [DN002 §9](DN002-task-state-machine.md) |
| DN002 附录 A | 自动布局版本 | [DN002 附录 A](DN002-task-state-machine.md) |
| DN002 附录 B | 等待用户时需求变更的备选方案（T292，存档） | [DN034 附录 A](DN034-requirement-change.md) |
| DN002 附录 C | 任务归档后归档会话的备选方案（T302，存档） | [DN037 附录 A](DN037-worker-session-titles.md) |
| DN002 附录 D | 新 attempt 执行目录缺省值的备选方案（T344，存档） | [DN002 附录 B](DN002-task-state-machine.md) |
| DN002 附录 E | 备用会话目录的备选方案（T363，存档） | [DN038 附录 A](DN038-spare-session-pool.md) |
| DN002 附录 F | 区分“进程停了”与“已归档或删除”的备选方案（T380，存档） | [DN038 附录 B](DN038-spare-session-pool.md) |
| DN002 附录 G | 一个任务的多个仓库的备选方案（T381，存档） | [DN039 附录 A](DN039-multiple-repositories.md) |
| DN002 附录 H | 每个仓库 code 任务上限的备选方案（T392，存档） | [DN040 附录 A](DN040-repo-code-task-cap.md) |
| DN004 §1 | 目标与变化 | [DN004 §1](DN004-worker-self-review.md) |
| DN004 §2 | 流程 | [DN004 §2](DN004-worker-self-review.md) |
| DN004 §3 | 评审器调用 | [DN004 §3](DN004-worker-self-review.md) |
| DN004 §3.1 | 评审器实现 | [DN004 §3.1](DN004-worker-self-review.md) |
| DN004 §3.2 | v1 实现范围 | [DN004 §3.2](DN004-worker-self-review.md) |
| DN004 §3.3 | 只读与隔离 | [DN004 §3.3](DN004-worker-self-review.md) |
| DN004 §3.4 | 评审模型的选择（T330） | [DN041](DN041-reviewer-models.md) |
| DN004 §3.5 | 评审线程的归档（T372） | [DN042](DN042-reviewer-thread-archive.md) |
| DN004 §3.6 | 多仓库任务（T387） | [DN039 §2](DN039-multiple-repositories.md) |
| DN004 §4 | 输出契约 | [DN004 §4](DN004-worker-self-review.md) |
| DN004 §5 | worker 处置规范 | [DN004 §5](DN004-worker-self-review.md) |
| DN004 §5.1 | 预算用完后由用户（或转交后的主会话）决定 | [DN004 §5.1](DN004-worker-self-review.md) |
| DN004 §6 | 主会话的复核 | [DN004 §6](DN004-worker-self-review.md) |
| DN004 §7 | 报告中的呈现 | [DN004 §7](DN004-worker-self-review.md) |
| DN004 §8 | 成本与时间 | [DN004 §8](DN004-worker-self-review.md) |
| DN004 §9 | 关闭自评审 | [DN004 §9](DN004-worker-self-review.md) |
| DN004 附录 A | 备选方案存档 | [DN004 附录 A](DN004-worker-self-review.md) |
| DN005 §1 | 目标 | [DN005 §1](DN005-history-import-and-resume.md) |
| DN005 §2 | 来源与现状（2026-11-05 快照） | [DN005 §2](DN005-history-import-and-resume.md) |
| DN005 §3 | 分类规则 | [DN005 §3](DN005-history-import-and-resume.md) |
| DN005 §4 | 导入过程 | [DN005 §4](DN005-history-import-and-resume.md) |
| DN005 §4.1 | 前置条件 | [DN005 §4.1](DN005-history-import-and-resume.md) |
| DN005 §4.2 | 步骤 | [DN005 §4.2](DN005-history-import-and-resume.md) |
| DN005 §4.3 | 时间与身份 | [DN005 §4.3](DN005-history-import-and-resume.md) |
| DN005 §4.4 | 幂等与增量 | [DN005 §4.4](DN005-history-import-and-resume.md) |
| DN005 §5 | resume | [DN046](DN046-resume.md) |
| DN005 §5.1 | resume 资料包 | [DN046 §1](DN046-resume.md) |
| DN005 §5.2 | 各状态的 resume 方式 | [DN046 §2](DN046-resume.md) |
| DN005 §5.3 | 不支持 resume 的任务 | [DN046 §3](DN046-resume.md) |
| DN005 §6 | 验证清单 | [DN005 §5](DN005-history-import-and-resume.md) |
| DN005 §7 | 回退 | [DN005 §6](DN005-history-import-and-resume.md) |
| DN006 §1 | 目标 | [DN006 §1](DN006-plugin-layer.md) |
| DN006 §2 | 插件类型一览 | [DN006 §2](DN006-plugin-layer.md) |
| DN006 §3 | 分层 | [DN006 §3](DN006-plugin-layer.md) |
| DN006 §4 | 两种执行方式：直接调用与委托操作 | [DN006 §4](DN006-plugin-layer.md) |
| DN006 §4.1 | 会话启动的两个阶段 | [DN006 §4.1](DN006-plugin-layer.md) |
| DN006 §5 | 公共约定 | [DN006 §5](DN006-plugin-layer.md) |
| DN006 §5.1 | 插件清单 | [DN006 §5.1](DN006-plugin-layer.md) |
| DN006 §5.2 | 通用规则 | [DN006 §5.2](DN006-plugin-layer.md) |
| DN006 §6 | P1 宿主集成（host integration） | [DN012](DN012-host-integration.md) |
| DN006 §6.1 | 它解决什么问题 | [DN012 §1](DN012-host-integration.md) |
| DN006 §6.2 | 接口 | [DN012 §2](DN012-host-integration.md) |
| DN006 §6.3 | 实现 | [DN012 §3](DN012-host-integration.md) |
| DN006 §7 | P2 会话适配器（session） | [DN013](DN013-session-adapters.md) |
| DN006 §7.1 | 职责与能力 | [DN013 §1](DN013-session-adapters.md) |
| DN006 §7.2 | 接口 | [DN013 §2](DN013-session-adapters.md) |
| DN006 §7.3 | 实现 | [DN013 §3](DN013-session-adapters.md) |
| DN006 §7.4 | 三个角色各自选用会话适配器 | [DN013 §4](DN013-session-adapters.md) |
| DN006 §7.5 | 宿主没有父子会话时的分组（T369） | [DN013 §5](DN013-session-adapters.md) |
| DN006 §8 | 用户输入、主会话判断与 P3 人类渠道 | [DN016](DN016-user-input-and-judgment.md) |
| DN006 §8.1 | 两类事项：先问用户，跨任务的交主会话 | [DN016 §1](DN016-user-input-and-judgment.md) |
| DN006 §8.1a | 在 worker 会话中直接问用户 | [DN016 §2](DN016-user-input-and-judgment.md) |
| DN006 §8.1b | 超时转交主会话 | [DN016 §3](DN016-user-input-and-judgment.md) |
| DN006 §8.1c | 迟到的答复 | [DN016 §4](DN016-user-input-and-judgment.md) |
| DN006 §8.2 | 判断方式：授权边界 + 综合判断 | [DN016 §5](DN016-user-input-and-judgment.md) |
| DN006 §8.3 | 主会话可以做出的决定 | [DN016 §6](DN016-user-input-and-judgment.md) |
| DN006 §8.4 | 决定记录与事后核对 | [DN016 §7](DN016-user-input-and-judgment.md) |
| DN006 §8.5 | 渠道接口 | [DN014 §1](DN014-human-channels.md) |
| DN006 §8.6 | 渠道实现 | [DN014 §2](DN014-human-channels.md) |
| DN006 §8.7 | Teams 答复的回收与登记 | [DN014 §3](DN014-human-channels.md) |
| DN006 §8.8 | Hub Portal | [DN014 §4](DN014-human-channels.md) |
| DN006 §8.9 | 例行会话（routine）与例行表 | [DN019](DN019-routine.md) |
| DN006 §8.9.1 | 例行会话的职责 | [DN019 §1](DN019-routine.md) |
| DN006 §8.9.2 | 例行表 | [DN019 §2](DN019-routine.md) |
| DN006 §8.9.3 | 每次运行 | [DN019 §3](DN019-routine.md) |
| DN006 §8.9.4 | 默认例行项：`handoff-scan` | [DN019 §4](DN019-routine.md) |
| DN006 §8.9.4a | 默认例行项：`session-scan` | [DN019 §5](DN019-routine.md) |
| DN006 §8.9.5 | Teams 例行项：`teams-replies` | [DN019 §6](DN019-routine.md) |
| DN006 §8.9.5a | worker 的 chat 监视项：`chat-watch`（T395） | [DN020](DN020-teams-chat-watch.md) |
| DN006 §8.9.6 | 执行者的维护 | [DN019 §7](DN019-routine.md) |
| DN006 §8.9.7 | 启动与参数 | [DN019 §8](DN019-routine.md) |
| DN006 §8.10 | 用户直接操作：终端命令与 Dashboard 应用 | [DN021](DN021-user-direct-operations.md) |
| DN006 §8.10“常驻服务” | （条目） | [DN022 §1](DN022-dashboard.md) |
| DN006 §8.10“按钮” | （条目） | [DN022 §2](DN022-dashboard.md) |
| DN006 §8.10“验收对话框” | （条目） | [DN024](DN024-acceptance-dialog.md) |
| DN006 §8.10“在 Dashboard 中回答问题” | （条目） | [DN025](DN025-answer-in-dashboard.md) |
| DN006 §8.10“新建任务” | （条目） | [DN026](DN026-new-task-in-dashboard.md) |
| DN006 §8.10“任务书” | （条目） | [DN022 §3](DN022-dashboard.md) |
| DN006 §8.10“单任务视图” | （条目） | [DN022 §4](DN022-dashboard.md) |
| DN006 §8.10“会话链接” | （条目） | [DN018 §1](DN018-workdeck-integration.md) |
| DN006 §8.10“路径与代理” | （条目） | [DN022 §5](DN022-dashboard.md) |
| DN006 §8.10“添加到主屏幕” | （条目） | [DN023](DN023-dashboard-home-screen.md) |
| DN006 §8.10“会话标签端点” | （条目） | [DN018 §2](DN018-workdeck-integration.md) |
| DN006 §8.10“workdeck 插件 manifest” | （条目） | [DN018 §3](DN018-workdeck-integration.md) |
| DN006 §8.10“follow-up” | （条目） | [DN036 §2](DN036-follow-up.md) |
| DN006 §8.10“名称” | （条目） | [DN022 §6](DN022-dashboard.md) |
| DN006 §8.10“顶部计数卡” | （条目） | [DN022 §7](DN022-dashboard.md) |
| DN006 §8.10“视图” | （条目） | [DN022 §8](DN022-dashboard.md) |
| DN006 §8.10“任务流” | （条目） | [DN027](DN027-task-flow.md) |
| DN006 §8.10“页面布局” | （条目） | [DN022 §9](DN022-dashboard.md) |
| DN006 §8.10“引用” | （条目） | [DN028 §1](DN028-task-references-and-cards.md) |
| DN006 §8.10“检索卡片” | （条目） | [DN028 §2](DN028-task-references-and-cards.md) |
| DN006 §8.10“Markdown 弹框” | （条目） | [DN022 §10](DN022-dashboard.md) |
| DN006 §8.10“执行目录中的产出” | （条目） | [DN029](DN029-outputs-in-work-dir.md) |
| DN006 §8.10“长期偏好页” | （条目） | [DN044 §2](DN044-preferences.md) |
| DN006 §8.10“自动刷新” | （条目） | [DN022 §11](DN022-dashboard.md) |
| DN006 §8.10“`views/STATUS.html` 保留” | （条目） | [DN022 §12](DN022-dashboard.md) |
| DN006 §8.11 | 经 workdeck 发到会话的消息（T332） | [DN018 §4](DN018-workdeck-integration.md) |
| DN006 §8.12 | 主会话中的快速提问：`qq:` 前缀（T397） | [DN017](DN017-quick-questions.md) |
| DN006 §9 | P4 存储后端与数据目录 | [DN015](DN015-storage-and-data-directory.md) |
| DN006 §9.1 | 产品 repo 与数据目录分离 | [DN015 §1](DN015-storage-and-data-directory.md) |
| DN006 §9.2 | 数据目录布局 | [DN015 §2](DN015-storage-and-data-directory.md) |
| DN006 §9.3 | 接口 | [DN015 §3](DN015-storage-and-data-directory.md) |
| DN006 §9.4 | 写入边界 | [DN015 §4](DN015-storage-and-data-directory.md) |
| DN006 §9.5 | 备份与恢复 | [DN015 §5](DN015-storage-and-data-directory.md) |
| DN006 §9.6 | 单写者与跨机器 | [DN015 §6](DN015-storage-and-data-directory.md) |
| DN006 §9.7 | 主会话可运行的维护 | [DN015 §7](DN015-storage-and-data-directory.md) |
| DN006 §9.8 | 自我更新：按改动决定步骤 | [DN030 §1](DN030-self-update.md) |
| DN006 §9.8.1 | 终端一条命令：`tsw host update`（T367，提议） | [DN031](DN031-host-update-command.md) |
| DN006 §9.8.2 | workdeck 拉起的 Dashboard 跟上更新（T382，提议） | [DN032](DN032-dashboard-follows-update.md) |
| DN006 §9.8.3 | 关闭宿主应用时自动更新（T398，提议） | [DN033](DN033-update-on-app-close.md) |
| DN006 §9.9 | 运行版本的记录 | [DN030 §2](DN030-self-update.md) |
| DN006 §10 | 组合示例 | [DN006 §6](DN006-plugin-layer.md) |
| DN006 §10.1 | Claude Code + Codex（默认组合） | [DN006 §6.1](DN006-plugin-layer.md) |
| DN006 §10.2 | 只有 Claude Code（没有 Codex） | [DN006 §6.2](DN006-plugin-layer.md) |
| DN006 §10.2a | Claude Code + Copilot CLI 评审 | [DN006 §6.3](DN006-plugin-layer.md) |
| DN006 §10.3 | 只有 Codex（原型，T369） | [DN006 §6.4](DN006-plugin-layer.md) |
| DN006 §10.4 | GitHub Copilot app + remote-hub Portal | [DN006 §6.5](DN006-plugin-layer.md) |
| DN006 §10.5 | Claude 主会话 + remote-hub worker | [DN006 §6.6](DN006-plugin-layer.md) |
| DN006 §11 | 能力缺失的影响 | [DN006 §7](DN006-plugin-layer.md) |
| DN006 §12 | 对其他文档的影响 | [DN006 §8](DN006-plugin-layer.md) |
| DN006 §13 | 待验证假设 | [DN006 §9](DN006-plugin-layer.md) |
| DN006 附录 A | 备选方案存档 | [DN006 附录 A](DN006-plugin-layer.md) |
| DN007 §1 | 要解决的问题 | [DN007 §1](DN007-ledger-and-context.md) |
| DN007 §2 | 三层存储 | [DN007 §2](DN007-ledger-and-context.md) |
| DN007 §3 | L1 投影 | [DN007 §3](DN007-ledger-and-context.md) |
| DN007 §3.1 | 表结构 | [DN007 §3.1](DN007-ledger-and-context.md) |
| DN007 §3.2 | 写路径 | [DN007 §3.2](DN007-ledger-and-context.md) |
| DN007 §3.3 | 读路径与新鲜度 | [DN007 §3.3](DN007-ledger-and-context.md) |
| DN007 §3.4 | 检查点与重建 | [DN007 §3.4](DN007-ledger-and-context.md) |
| DN007 §4 | 主会话在什么时候需要哪些历史 | [DN043 §1](DN043-context-retrieval.md) |
| DN007 §5 | L2 检索索引 | [DN043 §2](DN043-context-retrieval.md) |
| DN007 §5.1 | 任务卡片 | [DN043 §2.1](DN043-context-retrieval.md) |
| DN007 §5.2 | 全文与关键词索引 | [DN043 §2.2](DN043-context-retrieval.md) |
| DN007 §5.3 | 检索工具 | [DN043 §2.3](DN043-context-retrieval.md) |
| DN007 §5.4 | 索引更新与新鲜度 | [DN043 §2.4](DN043-context-retrieval.md) |
| DN007 §6 | 用户决定与偏好 | [DN044 §1](DN044-preferences.md) |
| DN007 §6.1 | 受理与派发时使用长期偏好（T287） | [DN044 §1.1](DN044-preferences.md) |
| DN007 §6.2 | 偏好的管理（T287） | [DN044 §1.2](DN044-preferences.md) |
| DN007 §6.3 | 任务结束时搜集偏好候选（T288） | [DN045](DN045-preference-candidates.md) |
| DN007 §7 | 主会话与 worker 的读取方式 | [DN043 §3](DN043-context-retrieval.md) |
| DN007 §7.1 | 主会话：分层读取 | [DN043 §3.1](DN043-context-retrieval.md) |
| DN007 §7.2 | worker：由 brief 提供，可读全部 | [DN043 §3.2](DN043-context-retrieval.md) |
| DN007 §8 | 导入的历史如何进入索引 | [DN043 §4](DN043-context-retrieval.md) |
| DN007 §9 | 配置 | [DN007 §4](DN007-ledger-and-context.md) |
| DN007 §10 | 与 orchestrator-agent 的对应 | [DN007 §5](DN007-ledger-and-context.md) |
| DN007 §11 | 待验证假设 | [DN007 §6](DN007-ledger-and-context.md) |
| DN007 §12 | 实现差距与分阶段交付（T275，2026-11-12） | [DN007 §7](DN007-ledger-and-context.md) |
| DN007 §12.1 | 核对结果 | [DN007 §7.1](DN007-ledger-and-context.md) |
| DN007 §12.2 | 第一阶段（T275） | [DN007 §7.2](DN007-ledger-and-context.md) |
| DN007 §12.3 | 第二阶段（后续任务） | [DN007 §7.3](DN007-ledger-and-context.md) |
| DN009 §1 | 目标与范围 | [DN009 §1](DN009-distribution-and-install.md) |
| DN009 §2 | 原则 | [DN009 §2](DN009-distribution-and-install.md) |
| DN009 §3 | 组成 | [DN009 §3](DN009-distribution-and-install.md) |
| DN009 §4 | 两条路径 | [DN009 §4](DN009-distribution-and-install.md) |
| DN009 §4.1 | 终端路径 | [DN009 §4.1](DN009-distribution-and-install.md) |
| DN009 §4.2 | 会话路径 | [DN009 §4.2](DN009-distribution-and-install.md) |
| DN009 §4.3 | 不可避免的重新加载 | [DN009 §4.3](DN009-distribution-and-install.md) |
| DN009 §5 | `tsw setup install` 的步骤 | [DN009 §5](DN009-distribution-and-install.md) |
| DN009 §6 | 要问用户的配置 | [DN009 §6](DN009-distribution-and-install.md) |
| DN009 §6.1 | 仓库在安装之后配置 | [DN009 §6.1](DN009-distribution-and-install.md) |
| DN009 §7 | 用户设置与 PATH（D2） | [DN009 §7](DN009-distribution-and-install.md) |
| DN009 §8 | 会话中的例外（D3） | [DN009 §8](DN009-distribution-and-install.md) |
| DN009 §9 | 验证 | [DN009 §9](DN009-distribution-and-install.md) |
| DN009 §10 | 幂等、升级、修复与卸载 | [DN009 §10](DN009-distribution-and-install.md) |
| DN009 §11 | 产品仓库的位置（D1） | [DN009 §11](DN009-distribution-and-install.md) |
| DN009 §12 | 操作系统 | [DN009 §12](DN009-distribution-and-install.md) |
| DN009 §13 | 对其他文档的影响 | [DN009 §13](DN009-distribution-and-install.md) |
| DN009 §14 | 待验证 | [DN009 §14](DN009-distribution-and-install.md) |
| DN009 §15 | 安装之后：第一个主会话与示例任务（提议，T308） | [DN047](DN047-first-session-and-example-task.md) |
| DN009 §15.1 | 安装会话不领租约 | [DN047 §1](DN047-first-session-and-example-task.md) |
| DN009 §15.2 | 安装后的引导 | [DN047 §2](DN047-first-session-and-example-task.md) |
| DN009 §15.3 | 示例任务 | [DN047 §3](DN047-first-session-and-example-task.md) |
| DN009 §16 | 终端入口的交互（T326） | [DN048](DN048-terminal-interaction.md) |
| DN009 §16.1 | 目标与边界 | [DN048 §1](DN048-terminal-interaction.md) |
| DN009 §16.2 | 做法（推荐） | [DN048 §2](DN048-terminal-interaction.md) |
| DN009 §16.3 | 交互规范 | [DN048 §3](DN048-terminal-interaction.md) |
| DN009 §16.4 | 何时启用，何时回退 | [DN048 §4](DN048-terminal-interaction.md) |
| DN009 §16.5 | 安装进度 | [DN048 §5](DN048-terminal-interaction.md) |
| DN009 §16.6 | 测试 | [DN048 §6](DN048-terminal-interaction.md) |
| DN009 附录 A | 备选方案存档 | [DN009 附录 A](DN009-distribution-and-install.md) |
| CC001 §1 | 范围 | [CC001 §1](claude-code/CC001-sessions-and-hooks.md) |
| CC001 §2 | 主会话 | [CC010 §1](claude-code/CC010-sessions.md) |
| CC001 §3 | worker 会话的创建 | [CC010 §2](claude-code/CC010-sessions.md) |
| CC001 §3.1 | 备用会话（T363） | [CC038](claude-code/CC038-spare-sessions.md) |
| CC001 §4 | 平台约束 | [CC010 §3](claude-code/CC010-sessions.md) |
| CC001 §5 | 角色解析依赖的宿主机制 | [CC011](claude-code/CC011-role-resolution.md) |
| CC001 §6 | hooks | [CC012 §2](claude-code/CC012-host-integration-and-hooks.md) |
| CC001 §6.1 | 注入消息的标记与 workdeck 消息（T332） | [CC018 §1](claude-code/CC018-workdeck.md) |
| CC001 §7 | 平台假设的 PoC 结果 | [CC001 §2](claude-code/CC001-sessions-and-hooks.md) |
| CC001 §7.1 | 没有用户 turn 时新建会话：计划任务启动器（T334 探针，2026-11-22） | [CC001 §2.1](claude-code/CC001-sessions-and-hooks.md) |
| CC004 §1 | 范围 | [CC004 §1](claude-code/CC004-reviewer.md) |
| CC004 §2 | 实测（T331，Claude Code 2.1.302，Windows） | [CC004 §2](claude-code/CC004-reviewer.md) |
| CC004 §3 | 调用约定 | [CC004 §3](claude-code/CC004-reviewer.md) |
| CC004 §4 | 结果判定 | [CC004 §4](claude-code/CC004-reviewer.md) |
| CC004 §5 | 能力声明 | [CC004 §5](claude-code/CC004-reviewer.md) |
| CC004 §6 | 已知限制 | [CC004 §6](claude-code/CC004-reviewer.md) |
| CC004 §7 | 验证 | [CC004 §7](claude-code/CC004-reviewer.md) |
| CC004 §8 | 列出可用模型（T330） | [CC041](claude-code/CC041-reviewer-models.md) |
| CC004 附录 A | `claude-subagent` 存档（T325 实现，T331 删除） | [CC004 附录 A](claude-code/CC004-reviewer.md) |
| CC006 §1 | 范围 | [CC006 §1](claude-code/CC006-plugins.md) |
| CC006 §2 | 宿主集成 `claude-code` | [CC012 §1](claude-code/CC012-host-integration-and-hooks.md) |
| CC006 §3 | 会话适配器 | [CC013](claude-code/CC013-session-adapter.md) |
| CC006 §4 | `in-session` 渠道 | [CC014 §1](claude-code/CC014-channels.md) |
| CC006 §5 | 委托操作示例 | [CC006 §2](claude-code/CC006-plugins.md) |
| CC006 §6 | 例行会话 | [CC019](claude-code/CC019-routine.md) |
| CC006 §6.1 | 启动 | [CC019 §1](claude-code/CC019-routine.md) |
| CC006 §6.2 | 每次运行 | [CC019 §2](claude-code/CC019-routine.md) |
| CC006 §6.3 | 宿主侧护栏与允许规则 | [CC019 §3](claude-code/CC019-routine.md) |
| CC006 §6.4 | 主会话的问题流程 skill | [CC016](claude-code/CC016-question-flow-skill.md) |
| CC006 §6.5 | 待验证（T243、T250 live） | [CC019 §4](claude-code/CC019-routine.md) |
| CC006 §6.6 | 停止与归档（T345） | [CC019 §5](claude-code/CC019-routine.md) |
| CC006 §7 | `teams-chat` 渠道 | [CC014 §2](claude-code/CC014-channels.md) |
| CC006 §8 | 会话能用到的 skill、MCP 与插件；仓库任务的 worktree | [CC006 §3](claude-code/CC006-plugins.md) |
| CC006 §8.1 | 宿主的发现规则 | [CC006 §3.1](claude-code/CC006-plugins.md) |
| CC006 §8.2 | 各会话能用到什么 | [CC006 §3.2](claude-code/CC006-plugins.md) |
| CC006 §8.3 | tsw 的做法 | [CC006 §3.3](claude-code/CC006-plugins.md) |
| CC006 §8.4 | Codex（记录，未实现） | [CC006 §3.4](claude-code/CC006-plugins.md) |
| CC006 §9 | worker 会话的标题与归档 | [CC037](claude-code/CC037-worker-session-titles.md) |
| CC006 §9.1 | 实测（T272，2026-11-11，auto 模式） | [CC037 §1](claude-code/CC037-worker-session-titles.md) |
| CC006 §9.2 | 主会话的做法 | [CC037 §2](claude-code/CC037-worker-session-titles.md) |
| CC006 §9.3 | 待验证 | [CC037 §3](claude-code/CC037-worker-session-titles.md) |
| CC006 §10 | gh 账号 skill 与受理与写任务书 skill（T279） | [CC006 §4](claude-code/CC006-plugins.md) |
| CC006 §10.1 | `gh-account` | [CC006 §4.1](claude-code/CC006-plugins.md) |
| CC006 §10.2 | `task-intake`（受理与写任务书） | [CC006 §4.2](claude-code/CC006-plugins.md) |
| CC006 §11 | 自我更新：载入时机与生效方式（T283） | [CC030 §1](claude-code/CC030-self-update.md) |
| CC006 §11.1 | 各类内容何时载入 | [CC030 §1.1](claude-code/CC030-self-update.md) |
| CC006 §11.2 | 生效方式与谁来做 | [CC030 §1.2](claude-code/CC030-self-update.md) |
| CC006 §11.3 | 更新 skill 与 `update-plan` | [CC030 §1.3](claude-code/CC030-self-update.md) |
| CC006 §11.4 | 接班主会话（`update.reload: new_session`） | [CC030 §1.4](claude-code/CC030-self-update.md) |
| CC006 §11.5 | 终端一条命令：`tsw host update`（T367，提议） | [CC031](claude-code/CC031-host-update-command.md) |
| CC006 §11.6 | 关闭 Claude app 时自动更新（T398，提议） | [CC033](claude-code/CC033-update-on-app-close.md) |
| CC006 §12 | Dashboard 常驻服务（Windows，T283） | [CC022](claude-code/CC022-dashboard-service.md) |
| CC006 §13 | workdeck 插件 manifest（T309） | [CC018 §2](claude-code/CC018-workdeck.md) |
| CC006 附录 A | 接手原 worktree 的备选方案（T344，存档） | [CC006 附录 A](claude-code/CC006-plugins.md) |
| CC007 §1 | 范围 | [CC045 §1](claude-code/CC045-preference-candidates.md) |
| CC007 §2 | 子代理 | [CC045 §2](claude-code/CC045-preference-candidates.md) |
| CC007 §3 | worker 的步骤 | [CC045 §3](claude-code/CC045-preference-candidates.md) |
| CC007 §4 | 主会话的步骤 | [CC045 §4](claude-code/CC045-preference-candidates.md) |
| CC007 §5 | 用户在终端处理 | [CC045 §5](claude-code/CC045-preference-candidates.md) |
| CC007 §6 | 待验证 | [CC045 §6](claude-code/CC045-preference-candidates.md) |
| CC007（全文） |  | [CC045](claude-code/CC045-preference-candidates.md) |
| CC008 §1 | 目标 | [CC008 §1](claude-code/CC008-guardrails.md) |
| CC008 §2 | 分工 | [CC008 §2](claude-code/CC008-guardrails.md) |
| CC008 §3 | block list | [CC008 §3](claude-code/CC008-guardrails.md) |
| CC008 §4 | 其他 hooks | [CC008 §4](claude-code/CC008-guardrails.md) |
| CC008 §5 | 现有校验逐项归类 | [CC008 §5](claude-code/CC008-guardrails.md) |
| CC008 §5.1 | hooks 守卫（`tsw/host/guard.py`） | [CC008 §5.1](claude-code/CC008-guardrails.md) |
| CC008 §5.2 | 身份与角色解析（`tsw/host/identity.py`、`tsw/cli.py`） | [CC008 §5.2](claude-code/CC008-guardrails.md) |
| CC008 §5.3 | 按角色开放 MCP 工具（`tsw/host/mcp.py`、`tsw/machine/base.py`） | [CC008 §5.3](claude-code/CC008-guardrails.md) |
| CC008 §5.4 | 状态机守卫（`tsw/machine/guards.py`） | [CC008 §5.4](claude-code/CC008-guardrails.md) |
| CC008 §5.5 | 用户来源 | [CC008 §5.5](claude-code/CC008-guardrails.md) |
| CC008 §5.6 | 账本与其他 | [CC008 §5.6](claude-code/CC008-guardrails.md) |
| CC008 §5.7 | 主会话自我更新：会话中的 `tsw host render`（T282） | [CC030 §2](claude-code/CC030-self-update.md) |
| CC008 §5.8 | 安装脚本 `tsw setup`（T305） | [CC008 §5.7](claude-code/CC008-guardrails.md) |
| CC008 §6 | 允许规则与 auto 模式规则 | [CC008 §6](claude-code/CC008-guardrails.md) |
| CC008 §7 | 对其他文档与代码的影响 | [CC008 §7](claude-code/CC008-guardrails.md) |
| CC008 §8 | 实现拆分（由用户决定） | [CC008 §8](claude-code/CC008-guardrails.md) |
| CC008 附录 A | worker 登记经 workdeck 的答复：备选方案（T343，存档） | [CC008 附录 A](claude-code/CC008-guardrails.md) |
| CC009 §1 | 范围 | [CC009 §1](claude-code/CC009-install.md) |
| CC009 §2 | 给用户的安装说明 | [CC009 §2](claude-code/CC009-install.md) |
| CC009 §3 | 插件与市场 | [CC009 §3](claude-code/CC009-install.md) |
| CC009 §4 | setup skill 与会话入口 | [CC009 §4](claude-code/CC009-install.md) |
| CC009 §5 | 用户设置与 auto 模式规则（`apply_user_settings`） | [CC009 §5](claude-code/CC009-install.md) |
| CC009 §6 | 会话中的例外（DN009 §8） | [CC009 §6](claude-code/CC009-install.md) |
| CC009 §7 | 重新加载 | [CC009 §7](claude-code/CC009-install.md) |
| CC009 §8 | Windows 上的入口与垫片 | [CC009 §8](claude-code/CC009-install.md) |
| CC009 §9 | 待验证（live）与 T308 的结论 | [CC009 §9](claude-code/CC009-install.md) |
| CC009 §10 | 试装发现与修改（T308） | [CC009 §10](claude-code/CC009-install.md) |
| CC009 §11 | Windows 终端中的交互（T326） | [CC048](claude-code/CC048-windows-terminal.md) |
| CX001 §1 | 范围 | [CX001 §1](codex/CX001-sessions-and-hosts.md) |
| CX001 §2 | Codex 的宿主能力与 Claude Code 对照 | [CX001 §2](codex/CX001-sessions-and-hosts.md) |
| CX001 §3 | 没有 Claude 时的角色组合 | [CX001 §3](codex/CX001-sessions-and-hosts.md) |
| CX001 §4 | worker 会话的两种适配器 | [CX013 §1](codex/CX013-session-adapters.md) |
| CX001 §4.1 | `codex-app`（delegated，经桌面 app 的工具） | [CX013 §1.1](codex/CX013-session-adapters.md) |
| CX001 §4.2 | `codex-app-server`（direct，T369 原型） | [CX013 §1.2](codex/CX013-session-adapters.md) |
| CX001 §5 | 角色解析：按每次调用的 `_meta` | [CX011](codex/CX011-role-resolution.md) |
| CX001 §6 | hooks、插件与护栏 | [CX001 §4](codex/CX001-sessions-and-hosts.md) |
| CX001 §7 | worker 会话的组织与聚合显示 | [CX018](codex/CX018-workdeck-aggregation.md) |
| CX001 §7.1 | workdeck 需要做什么 | [CX018 §1](codex/CX018-workdeck-aggregation.md) |
| CX001 §8 | 评审器：Copilot 的 Grok 与 MAI | [CX001 §5](codex/CX001-sessions-and-hosts.md) |
| CX001 §9 | 缺口与风险 | [CX001 §6](codex/CX001-sessions-and-hosts.md) |
| CX001 §10 | 原型（T369） | [CX001 §7](codex/CX001-sessions-and-hosts.md) |
| CX004 §1 | 范围 | [CX004 §1](codex/CX004-reviewer.md) |
| CX004 §2 | 主路径：App Server 一次性线程 | [CX004 §2](codex/CX004-reviewer.md) |
| CX004 §3 | 回退：`codex exec` | [CX004 §3](codex/CX004-reviewer.md) |
| CX004 §4 | v1 实现细节 | [CX004 §4](codex/CX004-reviewer.md) |
| CX004 §5 | 列出可用模型（T330） | [CX041](codex/CX041-reviewer-models.md) |
| CX004 §6 | 归档与续用（T372） | [CX042](codex/CX042-reviewer-thread-archive.md) |
| CX006 §1 | 范围 | [CX006 §1](codex/CX006-host-integration.md) |
| CX006 §2 | 选用：一个数据目录一个主宿主 | [CX006 §2](codex/CX006-host-integration.md) |
| CX006 §3 | 插件与 render | [CX012 §1](codex/CX012-host-integration.md) |
| CX006 §3.1 | Codex 插件 | [CX012 §1.1](codex/CX012-host-integration.md) |
| CX006 §3.2 | render 生成的说明 | [CX012 §1.2](codex/CX012-host-integration.md) |
| CX006 §3.3 | 能力缺失时的提示 | [CX012 §1.3](codex/CX012-host-integration.md) |
| CX006 §4 | hooks 与护栏 | [CX012 §2](codex/CX012-host-integration.md) |
| CX006 §4.1 | 事件 | [CX012 §2.1](codex/CX012-host-integration.md) |
| CX006 §4.2 | 身份 | [CX012 §2.2](codex/CX012-host-integration.md) |
| CX006 §4.3 | 信任与规则强度 | [CX012 §2.3](codex/CX012-host-integration.md) |
| CX006 §4.4 | block list 与沙箱 | [CX012 §2.4](codex/CX012-host-integration.md) |
| CX006 §5 | worker 承载与派发（`codex-app-server`） | [CX013 §2](codex/CX013-session-adapters.md) |
| CX006 §5.1 | 创建：`session_launch` | [CX013 §2.1](codex/CX013-session-adapters.md) |
| CX006 §5.2 | 承载：每一轮一个 Codex 自己的进程（G3） | [CX013 §2.2](codex/CX013-session-adapters.md) |
| CX006 §5.3 | 找回与第一轮之前的线程（G5） | [CX013 §2.3](codex/CX013-session-adapters.md) |
| CX006 §5.4 | 消息：`session_send` | [CX013 §2.4](codex/CX013-session-adapters.md) |
| CX006 §5.5 | 停止、标题与归档 | [CX013 §2.5](codex/CX013-session-adapters.md) |
| CX006 §6 | 能力声明与配置校验 | [CX012 §3](codex/CX012-host-integration.md) |
| CX006 §7 | 侧栏分组与标题 | [CX013 §3](codex/CX013-session-adapters.md) |
| CX006 §7.1 | 分组 | [CX013 §3.1](codex/CX013-session-adapters.md) |
| CX006 §7.2 | 标题 | [CX013 §3.2](codex/CX013-session-adapters.md) |
| CX006 §7.3 | 桌面 app 运行中看不到新线程（G6） | [CX013 §3.3](codex/CX013-session-adapters.md) |
| CX006 §8 | 安装（`tsw setup`） | [CX009](codex/CX009-install.md) |
| CX006 §9 | 实测清单（实现前，需要用户同意） | [CX006 §3](codex/CX006-host-integration.md) |
| CX006 §10 | 测试层级 | [CX006 §4](codex/CX006-host-integration.md) |
| CX006 §11 | 阶段 | [CX006 §5](codex/CX006-host-integration.md) |
| CX006 §12 | 风险 | [CX006 §6](codex/CX006-host-integration.md) |
| CX006 §13 | 实现记录（T371，S2、S3） | [CX006 §7](codex/CX006-host-integration.md) |
| CX006 §14 | 搁置状态与从这里继续（T371，2026-12-02） | [CX006 §8](codex/CX006-host-integration.md) |
| CX006 §14.1 | MCP 中启动的一轮会被调用方 Codex 一起结束（未解决） | [CX006 §8.1](codex/CX006-host-integration.md) |
| CX006 §14.2 | 改由桌面 app 托管线程的分析（未实测） | [CX006 §8.2](codex/CX006-host-integration.md) |
| CX006 §14.3 | 当时的其他状态 | [CX006 §8.3](codex/CX006-host-integration.md) |
| CP004 §1 | 范围 | [CP004 §1](copilot/CP004-reviewer.md) |
| CP004 §2 | 实测（T325，Copilot CLI 1.0.112，Windows） | [CP004 §2](copilot/CP004-reviewer.md) |
| CP004 §3 | 调用约定 | [CP004 §3](copilot/CP004-reviewer.md) |
| CP004 §4 | 结果判定 | [CP004 §4](copilot/CP004-reviewer.md) |
| CP004 §5 | 能力声明 | [CP004 §5](copilot/CP004-reviewer.md) |
| CP004 §6 | 已知限制 | [CP004 §6](copilot/CP004-reviewer.md) |
| CP004 §7 | 验证 | [CP004 §7](copilot/CP004-reviewer.md) |
| CP004 §8 | 列出可用模型（T330） | [CP041](copilot/CP041-reviewer-models.md) |
