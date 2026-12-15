# TaskSteward（任务管家）

一个可插拔宿主的任务编排器，默认宿主是 **Claude Code 桌面 app**，也可以经插件层接入 Codex、GitHub Copilot 或自建的远程会话中枢。

- 主会话（orchestrator）是 app 中的一个会话。
- 每个任务由主会话启动的关联子会话（worker）执行。
- worker 用 `review_run` 启动后台自评审，断线后可用 `review_status` 续查，再按结果决定是否迭代。开发任务保留仓库的评审要求，用 tsw 替代重复的代码评审工具，不替代人工审批或专项检查。
- worker 定稿后由主会话技术验收，最后交用户人工验收。
- 状态由事件账本驱动，可导入 orchestrator-agent 的全部历史。
- 运行数据（配置、任务书、账本、报告）放在与本 repo 分离的数据目录 `TSW_HOME`，不提交到本 repo；备份该目录即可。

当前阶段：**v1 开发中**。已实现数据目录、`fs` 存储、事件账本与投影、统一配置、调度租约、完整的任务状态机（DN002 的全部迁移与守卫，经 `tsw tool run` 调用）与 `tsw` 命令行；宿主集成（MCP、hooks、插件）、会话适配器与评审器、上下文检索按里程碑实现中。开发流程与规范见下文“参与开发”。

## 设计文档

每份文档都有 Markdown 与 HTML 两个版本，内容一致；HTML 可离线在浏览器打开并打印。

| 文档 | Markdown | HTML | 内容 |
| --- | --- | --- | --- |
| DN001 总体架构 | [md](docs/design/DN001-architecture.md) | [html](docs/design/DN001-architecture.html) | 背景、目标、术语、总体架构、角色、数据与存储概览、端到端流程、关键决策、PoC 结果、文档索引 |
| DN002 任务状态机 | [md](docs/design/DN002-task-state-machine.md) | [html](docs/design/DN002-task-state-machine.html) | 按主控视角划分状态的单张状态机（含 worker 内部评审子状态）与导入映射；完整迁移表、守卫条件、attempt 阶段、事件类型、不变量、异常恢复 |
| DN003 统一配置 | [md](docs/design/DN003-unified-config.md) | [html](docs/design/DN003-unified-config.html) | `config/task-steward.json` 完整示例、字段说明、校验与生效规则 |
| DN004 worker 自评审 | [md](docs/design/DN004-worker-self-review.md) | [html](docs/design/DN004-worker-self-review.html) | 评审流程、评审器调用（实现见 CX004、CC004、CP004）、可关闭的自评审、输出契约、处置规范、迭代决策、主控复核 |
| DN005 历史导入与 resume | [md](docs/design/DN005-history-import-and-resume.md) | [html](docs/design/DN005-history-import-and-resume.html) | 导入来源、分类规则、导入步骤、验证与回退 |
| DN006 插件层 | [md](docs/design/DN006-plugin-layer.md) | [html](docs/design/DN006-plugin-layer.html) | 四类插件（宿主集成、会话适配器、人类渠道、存储后端）的分层、执行方式与公共约定；组合示例；能力缺失的影响 |
| DN007 账本与上下文检索 | [md](docs/design/DN007-ledger-and-context.md) | [html](docs/design/DN007-ledger-and-context.html) | 三层存储、写读路径与重建；L1 投影 |
| DN008 校验原则 | [md](docs/design/DN008-guardrails.md) | [html](docs/design/DN008-guardrails.html) | 安全边界与信任假设；护栏只防诚实 agent 出错：确定性死规则、易用性优先、block list、escape |
| DN009 分发与安装 | [md](docs/design/DN009-distribution-and-install.md) | [html](docs/design/DN009-distribution-and-install.html) | 两条各自在一处完成的安装路径（终端、宿主会话）、共用的安装脚本 `tsw setup`、安装后单一来源、用户设置与会话例外 |
| DN010 会话模型与调度租约 | [md](docs/design/DN010-session-model.md) | [html](docs/design/DN010-session-model.html) | 主会话与 worker 子会话、平台约束与派发策略、调度租约、用户直接与 worker 对话、子代理的使用边界 |
| DN011 角色与工具面 | [md](docs/design/DN011-roles-and-tools.md) | [html](docs/design/DN011-roles-and-tools.html) | 角色解析、按角色的 MCP 工具、宿主集成的检查点 |
| DN012 宿主集成（P1） | [md](docs/design/DN012-host-integration.md) | [html](docs/design/DN012-host-integration.html) | 宿主集成插件（P1）解决的问题、接口与实现 |
| DN013 会话适配器（P2） | [md](docs/design/DN013-session-adapters.md) | [html](docs/design/DN013-session-adapters.html) | 会话适配器插件（P2）的职责、能力、接口与实现；三个角色的选用；没有父子会话时的分组 |
| DN014 人类渠道（P3） | [md](docs/design/DN014-human-channels.md) | [html](docs/design/DN014-human-channels.html) | 人类渠道插件（P3）的接口与实现、Teams 答复的回收与登记、Hub Portal |
| DN015 存储后端与数据目录（P4） | [md](docs/design/DN015-storage-and-data-directory.md) | [html](docs/design/DN015-storage-and-data-directory.html) | 存储后端插件（P4）；产品 repo 与数据目录分离、数据目录布局、写入边界、备份与恢复、单写者 |
| DN016 用户输入与主会话判断 | [md](docs/design/DN016-user-input-and-judgment.md) | [html](docs/design/DN016-user-input-and-judgment.html) | 两类事项（先问用户、跨任务的交主会话）、在 worker 会话中直接问用户、超时转交、迟到的答复、主会话的判断与决定记录 |
| DN017 主会话中的快速提问 qq: | [md](docs/design/DN017-quick-questions.md) | [html](docs/design/DN017-quick-questions.html) | 以 `qq:` 开头的快速提问在主会话中就地回答，不登记任务 |
| DN018 workdeck 集成 | [md](docs/design/DN018-workdeck-integration.md) | [html](docs/design/DN018-workdeck-integration.html) | 会话链接、会话标签端点、workdeck 插件 manifest、经 workdeck 发到会话的消息 |
| DN019 例行会话 | [md](docs/design/DN019-routine.md) | [html](docs/design/DN019-routine.html) | 例行会话的职责、例行表、每次运行、默认与 Teams 例行项、启动与参数 |
| DN020 worker 的 Teams chat 监视 | [md](docs/design/DN020-teams-chat-watch.md) | [html](docs/design/DN020-teams-chat-watch.html) | worker 在例行表中挂监视项，等 Teams chat 中的回复 |
| DN021 用户直接操作与终端命令 | [md](docs/design/DN021-user-direct-operations.md) | [html](docs/design/DN021-user-direct-operations.html) | 用户不经主会话直接验收、退回或取消任务：终端命令与可信来源 |
| DN022 Dashboard 应用 | [md](docs/design/DN022-dashboard.md) | [html](docs/design/DN022-dashboard.html) | Dashboard 应用：常驻服务、按钮、任务书、单任务视图、路径与代理、视图与页面布局、自动刷新 |
| DN023 Dashboard 添加到主屏幕 | [md](docs/design/DN023-dashboard-home-screen.md) | [html](docs/design/DN023-dashboard-home-screen.html) | 把 Dashboard 安装为主屏幕应用（PWA） |
| DN024 验收对话框 | [md](docs/design/DN024-acceptance-dialog.md) | [html](docs/design/DN024-acceptance-dialog.html) | Dashboard 中的验收对话框 |
| DN025 在 Dashboard 中回答问题 | [md](docs/design/DN025-answer-in-dashboard.md) | [html](docs/design/DN025-answer-in-dashboard.html) | 在 Dashboard 中回答问题 |
| DN026 在 Dashboard 中新建任务 | [md](docs/design/DN026-new-task-in-dashboard.md) | [html](docs/design/DN026-new-task-in-dashboard.html) | 在 Dashboard 中新建任务 |
| DN027 任务流 | [md](docs/design/DN027-task-flow.md) | [html](docs/design/DN027-task-flow.html) | 任务流：任务与依赖的节点图、布局与时间口径 |
| DN028 任务引用与检索卡片 | [md](docs/design/DN028-task-references-and-cards.md) | [html](docs/design/DN028-task-references-and-cards.html) | 任务引用与检索卡片 |
| DN029 执行目录中的产出 | [md](docs/design/DN029-outputs-in-work-dir.md) | [html](docs/design/DN029-outputs-in-work-dir.html) | 执行目录中的产出：登记、链接与显示 |
| DN030 自我更新 | [md](docs/design/DN030-self-update.md) | [html](docs/design/DN030-self-update.html) | 自我更新：按改动决定步骤、运行版本的记录 |
| DN031 终端一条命令更新：tsw host update | [md](docs/design/DN031-host-update-command.md) | [html](docs/design/DN031-host-update-command.html) | 终端一条命令更新：`tsw host update` |
| DN032 workdeck 拉起的 Dashboard 跟上更新 | [md](docs/design/DN032-dashboard-follows-update.md) | [html](docs/design/DN032-dashboard-follows-update.html) | workdeck 拉起的 Dashboard 跟上更新 |
| DN033 关闭宿主应用时自动更新 | [md](docs/design/DN033-update-on-app-close.md) | [html](docs/design/DN033-update-on-app-close.html) | 关闭宿主应用时自动更新 |
| DN034 需求变更 | [md](docs/design/DN034-requirement-change.md) | [html](docs/design/DN034-requirement-change.html) | 需求变更，与 worker 登记会话中的需求变更 |
| DN035 预启动 | [md](docs/design/DN035-pre-start.md) | [html](docs/design/DN035-pre-start.html) | 为已规划的任务预启动 worker 会话 |
| DN036 follow-up | [md](docs/design/DN036-follow-up.md) | [html](docs/design/DN036-follow-up.html) | follow-up：任务之后要做的事，与卡片上的显示 |
| DN037 worker 会话的标题与归档 | [md](docs/design/DN037-worker-session-titles.md) | [html](docs/design/DN037-worker-session-titles.html) | worker 会话的标题与归档 |
| DN038 备用会话池 | [md](docs/design/DN038-spare-session-pool.md) | [html](docs/design/DN038-spare-session-pool.html) | 备用会话池 |
| DN039 一个任务的多个仓库 | [md](docs/design/DN039-multiple-repositories.md) | [html](docs/design/DN039-multiple-repositories.html) | 一个任务的多个仓库，与多仓库任务的评审 |
| DN040 每个仓库的 code 任务上限 | [md](docs/design/DN040-repo-code-task-cap.md) | [html](docs/design/DN040-repo-code-task-cap.html) | 每个仓库同时运行的 code 任务上限 |
| DN041 评审模型的选择 | [md](docs/design/DN041-reviewer-models.md) | [html](docs/design/DN041-reviewer-models.html) | 评审模型的选择 |
| DN042 评审线程的归档 | [md](docs/design/DN042-reviewer-thread-archive.md) | [html](docs/design/DN042-reviewer-thread-archive.html) | 评审线程的归档 |
| DN043 任务上下文检索 | [md](docs/design/DN043-context-retrieval.md) | [html](docs/design/DN043-context-retrieval.html) | 主会话需要的历史、L2 检索索引、主会话与 worker 的读取方式、导入历史的索引 |
| DN044 长期偏好 | [md](docs/design/DN044-preferences.md) | [html](docs/design/DN044-preferences.html) | 用户决定与长期偏好、长期偏好页 |
| DN045 任务结束时搜集偏好候选 | [md](docs/design/DN045-preference-candidates.md) | [html](docs/design/DN045-preference-candidates.html) | 任务结束时搜集偏好候选 |
| DN046 resume | [md](docs/design/DN046-resume.md) | [html](docs/design/DN046-resume.html) | resume 资料包、各状态的 resume 方式 |
| DN047 安装之后：第一个主会话与示例任务 | [md](docs/design/DN047-first-session-and-example-task.md) | [html](docs/design/DN047-first-session-and-example-task.html) | 安装之后：第一个主会话与示例任务 |
| DN048 终端入口的交互 | [md](docs/design/DN048-terminal-interaction.md) | [html](docs/design/DN048-terminal-interaction.html) | 终端入口的交互：交互规范、启用与回退、安装进度 |
| CC001 Claude Code 上的会话与 hooks | [md](docs/design/claude-code/CC001-sessions-and-hooks.md) | [html](docs/design/claude-code/CC001-sessions-and-hooks.html) | DN001 在 Claude Code 上的范围与平台假设的 PoC 结果 |
| CC004 Claude Code 评审器 | [md](docs/design/claude-code/CC004-reviewer.md) | [html](docs/design/claude-code/CC004-reviewer.html) | `claude-headless`：tsw 启动的 `claude -p` 一次性只读评审 |
| CC006 Claude Code 插件 | [md](docs/design/claude-code/CC006-plugins.md) | [html](docs/design/claude-code/CC006-plugins.html) | 插件范围、委托操作示例、会话能用到的 skill / MCP / worktree、`gh-account` 与 `task-intake` skill |
| CC008 Claude Code 上的护栏 | [md](docs/design/claude-code/CC008-guardrails.md) | [html](docs/design/claude-code/CC008-guardrails.html) | block list 规则与 escape、现有校验逐项归类、允许规则 |
| CC009 Claude Code 上的安装 | [md](docs/design/claude-code/CC009-install.md) | [html](docs/design/claude-code/CC009-install.html) | 一步安装插件、改指本机检出、`/task-steward:setup`、用户设置与 auto 模式规则、Windows 入口与垫片 |
| CC010 Claude Code 上的会话 | [md](docs/design/claude-code/CC010-sessions.md) | [html](docs/design/claude-code/CC010-sessions.html) | 主会话指令、worker 会话的创建参数与平台约束 |
| CC011 Claude Code 上的角色解析 | [md](docs/design/claude-code/CC011-role-resolution.md) | [html](docs/design/claude-code/CC011-role-resolution.html) | 角色解析依赖的宿主机制 |
| CC012 Claude Code 宿主集成与 hooks | [md](docs/design/claude-code/CC012-host-integration-and-hooks.md) | [html](docs/design/claude-code/CC012-host-integration-and-hooks.html) | 宿主集成 `claude-code` 与 hooks |
| CC013 Claude Code 会话适配器 | [md](docs/design/claude-code/CC013-session-adapter.md) | [html](docs/design/claude-code/CC013-session-adapter.html) | 会话适配器 `claude-app` / `claude-headless` |
| CC014 Claude Code 上的人类渠道 | [md](docs/design/claude-code/CC014-channels.md) | [html](docs/design/claude-code/CC014-channels.html) | `in-session` 与 `teams-chat` 渠道 |
| CC016 Claude Code 主会话的问题流程 skill | [md](docs/design/claude-code/CC016-question-flow-skill.md) | [html](docs/design/claude-code/CC016-question-flow-skill.html) | 主会话的问题流程 skill |
| CC018 Claude Code 中的 workdeck 消息与插件 manifest | [md](docs/design/claude-code/CC018-workdeck.md) | [html](docs/design/claude-code/CC018-workdeck.html) | 注入消息的标记与 workdeck 消息、workdeck 插件 manifest |
| CC019 Claude Code 上的例行会话 | [md](docs/design/claude-code/CC019-routine.md) | [html](docs/design/claude-code/CC019-routine.html) | 例行会话的启动、每次运行、护栏与允许规则、停止与归档 |
| CC022 Dashboard 常驻服务（Windows） | [md](docs/design/claude-code/CC022-dashboard-service.md) | [html](docs/design/claude-code/CC022-dashboard-service.html) | Dashboard 常驻服务在 Windows 上的做法 |
| CC030 Claude Code 上的自我更新 | [md](docs/design/claude-code/CC030-self-update.md) | [html](docs/design/claude-code/CC030-self-update.html) | 自我更新的载入时机与生效方式、会话中的 `tsw host render` |
| CC031 Claude Code 上的 tsw host update | [md](docs/design/claude-code/CC031-host-update-command.md) | [html](docs/design/claude-code/CC031-host-update-command.html) | `tsw host update` 在 Claude Code 上的步骤 |
| CC033 关闭 Claude app 时自动更新 | [md](docs/design/claude-code/CC033-update-on-app-close.md) | [html](docs/design/claude-code/CC033-update-on-app-close.html) | 关闭 Claude app 时自动更新 |
| CC037 Claude Code 上 worker 会话的标题与归档 | [md](docs/design/claude-code/CC037-worker-session-titles.md) | [html](docs/design/claude-code/CC037-worker-session-titles.html) | worker 会话的标题与归档：实测与做法 |
| CC038 Claude Code 上的备用会话 | [md](docs/design/claude-code/CC038-spare-sessions.md) | [html](docs/design/claude-code/CC038-spare-sessions.html) | 备用会话 |
| CC041 Claude Code 评审器的模型列表 | [md](docs/design/claude-code/CC041-reviewer-models.md) | [html](docs/design/claude-code/CC041-reviewer-models.html) | `claude-headless` 评审器的模型列表 |
| CC045 Claude Code 中搜集偏好候选 | [md](docs/design/claude-code/CC045-preference-candidates.md) | [html](docs/design/claude-code/CC045-preference-candidates.html) | 任务结束时由子代理搜集偏好候选：启动方式、说明来源、worker 与主会话的步骤、用户确认 |
| CC048 Windows 终端中的交互 | [md](docs/design/claude-code/CC048-windows-terminal.md) | [html](docs/design/claude-code/CC048-windows-terminal.html) | Windows 终端中的交互 |
| CX001 Codex 上的会话与角色 | [md](docs/design/codex/CX001-sessions-and-hosts.md) | [html](docs/design/codex/CX001-sessions-and-hosts.html) | 没有 Claude 时的角色组合、Codex 宿主能力对照、hooks、评审器、缺口与原型（T369） |
| CX004 Codex 评审器 | [md](docs/design/codex/CX004-reviewer.md) | [html](docs/design/codex/CX004-reviewer.html) | `codex-app-server` 一次性线程与 `codex-exec` 回退 |
| CX006 Codex 宿主集成 | [md](docs/design/codex/CX006-host-integration.md) | [html](docs/design/codex/CX006-host-integration.html) | Codex 宿主子项目的范围、选用、实测清单、测试层级、阶段与风险（T371，已搁置，实现在标签 `archive/codex-host-t371`） |
| CX009 Codex 上的安装 | [md](docs/design/codex/CX009-install.md) | [html](docs/design/codex/CX009-install.html) | Codex 上的安装 |
| CX011 Codex 上的角色解析 | [md](docs/design/codex/CX011-role-resolution.md) | [html](docs/design/codex/CX011-role-resolution.html) | 按调用 `_meta` 的角色解析 |
| CX012 Codex 宿主集成 | [md](docs/design/codex/CX012-host-integration.md) | [html](docs/design/codex/CX012-host-integration.html) | Codex 插件与 render、hooks 与护栏、能力声明 |
| CX013 Codex 会话适配器 | [md](docs/design/codex/CX013-session-adapters.md) | [html](docs/design/codex/CX013-session-adapters.html) | worker 线程的两种适配器、承载与派发、侧栏分组与标题 |
| CX018 Codex 上 worker 的聚合显示与 workdeck | [md](docs/design/codex/CX018-workdeck-aggregation.md) | [html](docs/design/codex/CX018-workdeck-aggregation.html) | 没有父子会话时 worker 的聚合显示与 workdeck |
| CX041 Codex 评审器的模型列表 | [md](docs/design/codex/CX041-reviewer-models.md) | [html](docs/design/codex/CX041-reviewer-models.html) | `codex-app-server` 评审器的模型列表 |
| CX042 Codex 评审线程的归档与续用 | [md](docs/design/codex/CX042-reviewer-thread-archive.md) | [html](docs/design/codex/CX042-reviewer-thread-archive.html) | 评审线程的归档与续用 |
| CP004 Copilot CLI 评审器 | [md](docs/design/copilot/CP004-reviewer.md) | [html](docs/design/copilot/CP004-reviewer.html) | `copilot-cli`：`copilot -p` 一次性只读评审 |
| CP041 Copilot CLI 评审器的模型列表 | [md](docs/design/copilot/CP041-reviewer-models.md) | [html](docs/design/copilot/CP041-reviewer-models.html) | `copilot-cli` 评审器的模型列表 |

图的结构来源是 `docs/design/diagrams/*.mmd`（状态、迁移编号与标签的权威来源），文档引用同名 `.svg`：

- 彩色 SVG 由 `docs/design/diagrams/draw.py` 按手工布局生成（读取 `.mmd` 的标签），运行 `python -X utf8 docs/design/diagrams/draw.py`；
- `docs/design/diagrams/check.py` 校验 XML 合法性，以及每条迁移、节点、编号是否都在 SVG 中可见，结果写入 `validation.json`；
- `docs/design/diagrams/auto/` 下是 Mermaid 自动布局的全量拓扑图，仅作结构核对。

修改 `.mmd` 后需要同步调整 `draw.py` 中的布局坐标，再运行两个脚本。

## 参与开发

所有改动遵循 [AGENTS.md](AGENTS.md)：开始前先读它，再按其中的表读对应的专题文档。

| 文档 | 内容 |
| --- | --- |
| [开发流程](docs/development/workflow.md) | 从改代码到合并的每一步：门禁、证据、失败处理 |
| [测试层级](docs/development/testing-layers.md) | unit、component、surface、conformance、live 五个层级与 live 场景 |
| [测试环境](docs/development/test-environments.md) | 临时数据目录、子进程环境隔离、live 运行清单与清理 |
| [use-case 目录](docs/development/use-cases.md) | use case 与状态迁移清单、测试标记、目录检查 |
| [CI](docs/development/ci.md) | GitHub Actions（Windows）、阶段与汇总检查 `Gate` |
| [评审与合并](docs/development/review.md) | 独立评审、PR 模板、合并条件与需要用户确认的范围 |
| [代码质量](docs/development/code-quality.md) | 警告即错误、只依赖标准库、开发依赖 |
| [兼容性](docs/development/compatibility.md) | 账本、配置、插件接口等契约的版本规则 |
| [文档](docs/development/docs.md) | 语言与格式、HTML 生成、设计文档、公开仓库卫生 |
| [发布](docs/development/release.md) | 版本与发布（v1 开发期间不发布） |
| [决定记录](docs/decisions/README.md) | 已确认的决定 |

## 开始使用（开发中）

前提：Windows、Python 3.10+、git、Claude Code（桌面 app 与 `claude` 命令行），以及用作 worker 自评审的一个评审器命令行（Codex 的 `codex`、GitHub Copilot CLI 的 `copilot` 或 Claude Code 的 `claude`，已登录；没有时安装照常完成，但任务完成不了自评审，也可以选择不做自评审）。安装时从所选评审器在本机实际可用的模型中选评审模型与推理强度，之后可以在会话外的终端用 `tsw reviewer set`、或在主会话中更换（[DN041](docs/design/DN041-reviewer-models.md)）。运行时只依赖标准库，不需要 pip。两条安装路径任选其一，各自在一处做完（[DN009](docs/design/DN009-distribution-and-install.md)、[CC009](docs/design/claude-code/CC009-install.md)）。

**在终端安装**（PowerShell）：

```powershell
git clone https://github.com/flyrobin620/task-steward.git "$env:LOCALAPPDATA\TaskSteward\task-steward"
& "$env:LOCALAPPDATA\TaskSteward\task-steward\setup.ps1"
```

脚本先探测 Python、git 与 Claude Code（缺少 Python 或 git 时问你是否用 winget 安装），再问几个问题（选择题用方向键与回车选择；数据目录位置必须由你给出，没有默认值），显示计划请你确认，然后做完全部步骤并核对。不在交互终端中运行或加 `-Plain` 时改为逐行文字问答。Windows 上推荐这条路径。

**在 Claude 中安装**：先完全退出 Claude app（app 运行时添加 GitHub 插件市场会失败），在 PowerShell 中运行：

```powershell
claude plugin marketplace add https://github.com/flyrobin620/task-steward.git
claude plugin install task-steward@task-steward
```

然后打开 Claude app，在任意一个新会话中输入 `/task-steward:setup`。setup 在会话中提问（同样要求你给出数据目录位置）并做完。过程中 Claude 会请你批准几条命令（克隆仓库、写用户设置与 PATH、登记 Dashboard 计划任务等）。

**装好之后**：完全退出并重新打开 Claude app，在数据目录中新建一个会话，输入 `/tsw-orchestrate` 开始主会话（以后每次开主会话都这样；换主会话时先在旧主会话中交接调度租约，否则新会话只读）。新环境里主会话先给你导览，并提议一个示例任务（之后随时说“开始示例任务”）：主会话登记一个示例任务并派发给 worker，worker 写一份记录这个任务自己执行过程的报告（状态机、向你提问与超时转交、与评审器的互动、follow-up），最后引导你在 Dashboard 中看报告并验收。

只想问主会话一个问题、不想让它起任务时，以 `qq:` 或 `qq：` 开头（例如“qq: T391 合并了吗”，在 app、workdeck 门户或 Dashboard「新建任务」中都可以）：主会话尽量在会话内回答；它认为确实需要一个任务时，会先说明理由，等你同意后再登记（[DN017](docs/design/DN017-quick-questions.md)）。

两条路径做的事相同（`tsw setup install`）：在 `%LOCALAPPDATA%\TaskSteward\bin` 放 `tsw` 垫片并加入用户级 PATH、把插件来源指向本机检出、建好数据目录与基础配置、在 Claude Code 用户设置中写入数据目录位置（`env.TSW_HOME`）、插件使用的解释器（`env.TSW_PYTHON`）与 tsw 的 auto 模式规则（先备份）、生成主会话的说明与 skill、按你的选择登记 Dashboard 常驻服务。安装记录在 `%LOCALAPPDATA%\TaskSteward\install.json`；重跑任一路径只做缺少或不一致的部分。要管理的仓库不在安装中配置：重启后在主会话中告诉它要管理哪些仓库，由主会话逐个加入配置。之后的更新在主会话中说“更新 tsw”，或在终端运行 `tsw host update`（需要重启 Claude app 的更新，主会话会请你这样做）。卸载用 `tsw setup uninstall`：它把安装脚本改动的东西恢复原样（Dashboard 服务、用户设置、`tsw` 垫片与 PATH；插件与市场回到安装前的状态，安装前就已装好的插件保留），数据目录与产品检出永远不删。要从干净的环境重装，再删除数据目录与 `%LOCALAPPDATA%\TaskSteward`，并在 app 退出时运行 `claude plugin uninstall task-steward@task-steward` 与 `claude plugin marketplace remove task-steward`。

开发者也可以在本仓库中用可编辑安装代替垫片：`python -m pip install -e .`，再 `tsw init --home <数据目录> --remember`（把数据目录记在本仓库的 `.local/tsw-home`，终端不必设置 `TSW_HOME`）；插件与用户设置的安装步骤见 `tsw host install-hint`。

### 哪些命令在哪里运行

- **运行时**（tsw 的代码）在产品检出中：安装后 PATH 中的 `tsw` 垫片运行检出中的启动器，在任何目录都找得到它。Claude Code 的会话通过插件里的启动器运行 tsw。
- **数据目录**（账本、任务书、报告）按顺序定位：当前目录所在的、声明了 `claim_sessions` 的数据目录（只用于 live 测试隔离）→ 环境变量 `TSW_HOME` → 本仓库的 `.local/tsw-home` → `~/.tsw`。`tsw home` 显示找到的目录和依据。
- **当前目录**影响上面的 `claim_sessions` 和 worker 自评审。在 worker 的执行目录中，`tsw review status --wait --json` 等待 MCP 已启动的评审，`tsw review run` 则同步运行一轮，不要用它查询进度。`backup`、`restore` 的相对路径按当前目录解析。
- 这些命令由你在**会话外的终端**中运行。Claude 会话中只能运行只读命令，写操作经 tsw MCP 工具；验收、退回、取消和 Dashboard 应用在任何会话中都会被拒绝，以免会话替你做决定（[DN021](docs/design/DN021-user-direct-operations.md)）。例外是自我更新：你在主会话中说“更新 tsw”，主会话按 `tsw-update` skill 拉取、运行 `tsw host update-plan` 与 `tsw host render`、重启 Dashboard 常驻服务（`tsw dashboard restart`），再按配置 `update` 请你重启 Claude app（或换到接班主会话、输入 `/compact`）；其他会话运行这些命令会被拒绝（[DN030 §1](docs/design/DN030-self-update.md)）。需要重启 Claude app 或要改用户设置中的 auto 模式规则时，主会话请你在终端运行 `tsw host update`：它一条命令做完终端能做的部分，只在改规则与需要重启时问你，结束后你重启 app、回主会话说一句即可（[DN031](docs/design/DN031-host-update-command.md)）。安装脚本 `tsw setup install` / `uninstall` 也可以在还没有绑定数据目录的会话（第一次安装）与主会话中运行，worker 与例行会话会被拒绝（[DN009 §8](docs/design/DN009-distribution-and-install.md)）。

### 需要你运行的命令

```text
tsw home                                     显示数据目录与定位依据
tsw setup install --interactive              安装或修复（与 setup.ps1 相同；只做缺少或不一致的部分）
tsw setup verify [--after-reload]            核对安装结果（重启 Claude app 之后加 --after-reload）
tsw setup uninstall                          卸载安装脚本加入的内容（数据目录与产品检出保留）
tsw init --home <目录> --remember            初始化数据目录并记为本仓库的数据目录
tsw host install-hint                        显示手工安装的步骤（与 tsw setup 同源）
tsw host render                              更新主会话的 CLAUDE.md、skill、worker 说明与插件副本（产品更新后；
                                             主会话经你确认后也可以运行）
tsw host update-plan                         自我更新要做什么：从运行中的版本到 HEAD 的改动类别与动作（只读）
tsw host update                              一条命令更新：拉取（CI 通过、只快进）、重跑安装、render、插件副本、
                                             重启 Dashboard、更新 auto 模式规则（先备份），最后列出要你做的事；
                                             --no-pull 用检出现状，--allow-ci-failure 不看 CI
tsw dashboard                                打开 TaskSteward Dashboard：浏览器中查看任务，验收（同时逐条处理 follow-up）、退回、取消
                                             （与 tsw status serve 相同）
tsw dashboard install  /  uninstall          把 Dashboard 装成登录时启动的常驻服务（Windows，固定端口）/ 删除
tsw dashboard open                           用浏览器打开常驻服务（第一次带令牌，之后可安装为 PWA）
tsw dashboard status  /  restart             常驻服务的状态 / 重启（更新后；主会话也可以重启）
tsw task accept T255 [--note "看过报告"]     验收待验收的任务（先显示任务并要求确认；--yes 跳过）
tsw task reject T255 --reason "缺少导出"     退回待验收的任务
tsw task cancel T255                         取消任务（有运行中的 worker 时须先由主会话停止）
tsw lease show                               查看调度租约
tsw lease takeover --session <新主会话 ID> --from-session <原主会话 ID>
                                             原主会话已停止时接管租约（另一台机器上的加 --from-machine）
tsw lease release --session <主会话 ID>       释放租约
tsw backup <空目录>  /  tsw restore <备份>   在线备份 / 恢复到空的数据目录
tsw quiesce  /  tsw resume-writes            静止数据目录（之后可直接复制）/ 解除
tsw ledger audit  /  tsw ledger rebuild      审计账本 / 从账本重建投影
tsw context rebuild                          重建任务检索索引（任务卡片、关键词与全文，DN007）
tsw preference list [--repo task-steward] [--all]
                                             列出你的长期偏好（默认只列现行的）
tsw preference record --scope global --topic PR --text "…" [--supersedes P-4]
                                             记录一条长期偏好；改一条就是带 --supersedes 记录新的
tsw preference revoke P-4 --reason "不再需要"  撤销一条长期偏好（历史保留）
tsw config show  /  tsw config validate      查看 / 校验统一配置
```

`tsw dashboard`（即 `tsw status serve`）打开 TaskSteward Dashboard。它只监听本机，每次启动输出一个带一次性令牌的地址并在浏览器中打开；页面与数据目录中的 `views/STATUS.html` 相同，另有按钮，报告与 PR 链接照常可点。页面有三种视图：按状态分组、按时间顺序，以及按依赖关系画出的任务流（依赖方在左、被依赖的任务在右，即从右向左完成；由 follow-up 转来的任务在来源左边；其余按最近一次业务变化越新越靠左，归档等收尾记账不改变位置；每个仓库一条泳道，每条线有自己的通道，可选折线或曲线，引用默认不显示、悬停卡片时显示）；顶部的计数卡只列出有任务的状态。筛选、视图与滚动位置在自动刷新后保留。每张卡片的「详情」打开该任务的单任务视图（`/tasks/<任务>`），列出需求与历史 revision、每个 attempt 与它的会话、提交与评审轮次、产出、依赖、问题和时间线；有会话的 attempt 带会话链接，点击在 Claude 桌面 app 中打开该会话。页首的「长期偏好」打开偏好页（`/preferences`）：按范围与主题列出你的长期偏好，带原文、来源、替代关系与撤销状态，也可以在页面上记录、替代、撤销（先确认，记为你本人的操作，与 `tsw preference` 命令相同）。页头标题旁的「＋ 新建任务」（小圆标为可用的备用会话数）打开「新建任务」：写下要做的事，确认后它作为你的话发给主会话，主会话照常登记、规划并派发（[DN038](docs/design/DN038-spare-session-pool.md)）。按 Ctrl+C 停止。`views/STATUS.html` 仍在每次提交后生成，可以离线打开，但没有按钮。

不想每次在终端启动时，在 Windows 上运行一次 `tsw dashboard install`：它登记一个登录时启动的计划任务，服务固定监听 `http://127.0.0.1:47800/`（配置 `dashboard.port`），令牌保存在数据目录之外、会话读不到的位置。之后运行 `tsw dashboard open` 用浏览器打开，第一次访问后浏览器记住登录，可以把这个地址安装为 PWA（页面带 manifest 与 TaskSteward 图标，经 workdeck gateway 也可以在 iPhone Safari 上“添加到主屏幕”）；产品更新时主会话会重启它（[DN022 §1](docs/design/DN022-dashboard.md)）。

### 从 workdeck 门户操作

装了 workdeck 并接入了 Dashboard（安装的第 7 步）时，可以在 workdeck 门户中给主会话或某个 worker 会话发消息。经 workdeck 发来的消息按你本人在该会话中说的话处理：例如给主会话发“T308 验收，follow-up 1 和 3 转任务”，主会话会直接验收并转任务；给正在问你问题的 worker 发答复，它照常登记（[DN018 §4](docs/design/DN018-workdeck-integration.md)）。其他 Claude 会话转述的“用户说”仍然不算。你在 Dashboard 中回答问题或新建任务时发到会话的消息，门户显示为 TaskSteward Dashboard 的气泡（Dashboard 的插件 manifest 用 `senders` 声明）。

有几件事宿主不允许由消息促成，仍要你在 Claude app 中说一句话或在终端运行：新建会话（主会话改用预先建好的备用会话；没有待命会话、也没有可用的备用会话时，新派发的任务留在“待启动”，主会话会告诉你。备用会话只在你于 app 中亲手输入的一轮里补充）、`tsw host render` 与 `tsw setup install` 这类改写 Claude 设置与 `CLAUDE.md` 的操作，以及上面只能在终端运行的命令。

在 bypass 权限模式下运行的会话会扣留 workdeck 发来的消息，等你在 app 中放行，过期后丢弃。要让它们直接收到，在 Claude Code 的用户设置（`~/.claude/settings.json`）中加 `"crossSessionInbound": "accept"`。这是 Claude Code 的设置，安装脚本不写它，会话也不会替你改（[CC018 §1](docs/design/claude-code/CC018-workdeck.md)）。

开发者另需安装开发工具（`pip install -r requirements-dev.txt`），并用 `python tools/gate.py` 运行本地门禁。

## 仓库布局

```text
task-steward/
  docs/design/            设计文档（md + html）与图
  docs/development/       开发规则
  docs/decisions/         决定记录
  docs/use-cases/         use-case 目录与状态迁移清单
  plugin/                 Claude Code 插件：hooks、MCP 配置；roles/worker.md 是 worker 说明的唯一来源（tsw host render 把它与主会话 skill 生成在数据目录）
  tsw/                    核心库与 CLI：数据目录、存储、账本、投影、任务（逐步扩展）
  tests/                  unit / component / surface / conformance 测试
  tools/                  门禁、文档生成与检查（live 场景在后续里程碑加入）
```

## 许可

[MIT](LICENSE)
