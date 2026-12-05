# 规则变更记录

修改 `AGENTS.md`、子目录中的 `AGENTS.md` 或任何规则文档，或者把规则移到别处之前，读本文。

- 在规则所在位置修改，不追加带日期的“取代”段落。
- 每次变更都记录在下表：日期、变更、原位置、新位置、原因。规则不能在缩短文件时悄悄消失。
- `AGENTS.md` 不超过 150 行、10 KB。只与某类工作有关的内容移到专题文档，并在第 2 节的表中加一行。
- Markdown 链接不会让 agent 读取被链接的文件，只有第 2 节的表会。因此每个专题文档都要在那张表中有
  触发行。
- 子目录中的 `AGENTS.md` 按目录生效，而不是按任务。CI、兼容性这类横跨多个目录的主题放在专题文档里，
  用意图触发。
- `CLAUDE.md` 只引用 `AGENTS.md`，`.github/copilot-instructions.md` 只指向它；规则不在这两个文件中重复。

| 日期 | 变更 | 原位置 | 新位置 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-05 | 初始开发规则 | — | `AGENTS.md` 与 `docs/development/*` | 进入 v1 开发前制定，见 [0001](../decisions/0001-development-process.md) |
| 2026-11-06 | 编排器派发的任务由 worker 自己合并，编排者合并后核对；敏感改动类别全部保留，用户确认由 worker 在自己的会话中取得 | `AGENTS.md` 第 4 节第 6 步、`workflow.md`、`review.md`（编排者验收后合并） | 同一位置 | 用户决定，见 [0002](../decisions/0002-worker-merges.md) |
| 2026-11-07 | live 场景的入口 `tools/live.py` 与实际用法：运行目录可放到数据目录之外但不能在启动它的会话的数据目录中；目标仓库的远端是运行目录中的裸仓库，GitHub 由替身模拟（模拟证据）；`host-e2e` 由用户在 app 中按 `OPERATOR.md` 操作后 `verify`；Claude 会话由操作者归档后 `cleanup --archived` 记入清单；`reviewer` 中未实现的评审器报告为未验证 | `testing-layers.md`、`test-environments.md` 的 live 部分 | 同一位置 | T241 真机运行，用户 2026-11-07 决定 claude-headless 拆为后续任务 |
| 2026-11-09 | live `host-e2e` 的执行目录不再写任何设置文件，运行的数据目录以 `claim_sessions` 让 worker 找到它；`prepare` 先检查已安装插件所用的运行时认识 `claim_sessions` | `test-environments.md`（执行目录写 `settings.local.json`） | 同一位置 | 带设置文件的文件夹会再次要求信任（T245 live 实测），用户要求改为可选参数覆盖 `TSW_HOME` |
| 2026-11-08 | 合并授权不再限于开发任务；合并后的 `main` CI 与需要合并后运行的 live 由 worker 完成，编排者只核对证据；须用户确认才能合并的类别缩小为规则 / 决定与设计文档，一个任务确认一次（增删护栏规则、改变已确认决定除外） | `AGENTS.md` 第 4 节第 6、7 步、`workflow.md`、`review.md` | 同一位置（第 4 节新增“合并后”一步） | 用户决定，见 [0003](../decisions/0003-worker-delivery-loop.md) |
| 2026-11-08 | 设计文档分两层：`DN*` 只写与宿主无关的原则与设计，宿主实现放在 `docs/design/<宿主>/`（`claude-code/CC*`、`codex/CX*`），编号与所实现的 DN 相同 | — | `docs/development/docs.md`“设计文档”、`AGENTS.md` 开头 | 用户在 T242 中要求原则与 Claude 实现分开存放 |
| 2026-11-09 | 开发期插件清单与市场条目不写 `version`；产品更新后运行 `tsw host render`，它幂等地运行宿主的插件更新（`claude plugin update`）并报告副本是否一致 | — | `release.md`“当前状态” | T247：固定的 `0.1.0-dev` 让已安装的副本停在第一次安装时；用户决定由 host render 包装各宿主的更新 |
| 2026-11-09 | 新增 live 场景 `routine-e2e`（例行会话、超时转交与主会话代答、经 Teams 转达与答复登记）；超时转交从 `host-e2e` 的覆盖范围中移出 | `testing-layers.md` 的场景表（`host-e2e` 含超时转交） | 同一位置 | T243：超时转交改由例行会话完成，用户 2026-11-09 确认例行表设计 |
| 2026-11-09 | `routine-e2e` 增加检查 W：主会话是否被例行会话的定时运行唤醒改由主会话的 hook 记录判定，操作者不再回答 `--woken-by-ticks`（保留为只作记录） | `testing-layers.md` 场景表（检查 O 含操作者观察的唤醒） | 同一位置 | T250：T243 的检查 O 依赖操作者观察漏判了每次运行的唤醒；用户 2026-11-09 确认方案 |
| 2026-11-10 | 新增 live 场景 `handoff-e2e`（主会话 A 让出调度租约、B 领取，worker 的唤醒消息到达 B 而不是 A，B 按会话 ID 回复 worker） | — | `testing-layers.md` 的场景表与运行方式 | T254：主会话交接与唤醒目标改为持租主会话，需要真实 app 中的证据 |
| 2026-11-11 | 新增 live 场景 `change-e2e`（任务经主会话技术验收后，用户在 worker 会话中追加要求，worker 自己登记需求变更并重新交付，主会话再次验收） | — | `testing-layers.md` 的场景表与运行方式 | T262：worker 凭用户在本会话中的原话登记需求变更（DN034 §2），需要真实 app 中的证据 |
| 2026-11-19 | 分发方式的 `TODO(decision)` 改为已决定：本仓库自带插件市场清单，两条安装路径（终端、宿主会话），安装后插件来源指向本机检出，不发布到包仓库 | `release.md`（提议：按标签安装） | 同一位置，设计见 DN009 | T305：用户确认分发与安装设计（D1–D3） |
| 2026-11-20 | `main` 的保护规则已由 ruleset `main protection` 启用（必需检查 `Gate`、要求 PR、解决对话、分支须最新、禁止直接推送与强推，admin 可绕过仅用于紧急修复）；写明 agent 用所有者账号合并时不绕过 | `review.md`“合并” | 同一位置 | T316：按 [0001](../decisions/0001-development-process.md) 启用，用户 2026-11-20 决定 admin 可绕过 |
| 2026-11-20 | 测试进程不刷盘（`os.fsync` 为空操作，SQLite `synchronous = OFF`）；测试启动的子进程照常刷盘 | — | `test-environments.md` 的 CI 层级 | T317：并行的测试进程同时刷盘时在 CI runner 上排队，component 层级慢 5–10 倍 |
| 2026-11-20 | CI 按改动范围选择阶段（组件图 `tools/scope.json`、`tools/scope.py`、标签 `ci:all`，`Gate` 核对计划与实际）；目录检查拆为每次运行的静态部分与随测试的覆盖部分，覆盖报告 `catalog-coverage.json` 作为产物；目录条目字段完整、`requiredTiers` 与 `omittedTiers` 互斥；文档检查拒绝孤立的 HTML 视图；规则文档写到的命令与标签由 `docs` 检查核对；use-cases.md 规则 5 写明实际比对的表面（CLI 命令、tsw 工具、MCP 工具） | `ci.md`（每次运行全部阶段，超过约 15 分钟再加 scope；阶段表把目录检查放在 docs）；`use-cases.md` 规则 5（含 CLI 选项、hooks、插件接口方法）与覆盖报告；`docs.md` | 同一位置 | T318（F-T314-3、F-T314-4）：规则写到的检查与实现不一致（G5），只改文档的 PR 也跑全部测试（G2） |
| 2026-11-21 | 宿主实现文档增加 GitHub Copilot 的前缀 `copilot/CP<nnn>-*.md`；live 场景 `reviewer` 覆盖的评审器改为 `codex-app-server`、`copilot-cli`、`claude-subagent`（`claude -p` 评审器 `claude-headless` 不实现）；替换的外部平台列入 `copilot` 命令行 | `docs.md`（只有 Claude Code 与 Codex 两个前缀）；`testing-layers.md`（`claude-headless` 与 `claude -p` 评审） | 同一位置 | T325：Copilot CLI 与 Claude 子代理评审器，用户在 T325 会话确认设计（“确认设计”） |
| 2026-11-21 | live 层级与场景 `reviewer` 覆盖的 Claude 评审器改为 tsw 启动的 `claude -p`（`claude-headless`），删除 `claude-subagent` | `testing-layers.md`（Claude 子代理评审、`claude-subagent`） | 同一位置 | T331：评审结果不经 worker 转交，用户 2026-11-21 “F-T325-3 转任务，删掉 claude-subagent”；记录于决定 [0004](../decisions/0004-remove-claude-subagent-reviewer.md) |
| 2026-11-22 | PR 评审的评审器写明与 worker 自评审相同（DN004 §3，由 tsw 启动、只读、结果由 tsw 读回）：默认 `codex-app-server`，作者为 Codex 时改用 `claude-headless`（CC004）或 `copilot-cli`（CP004）并同时改 `roles.reviewer.model`，不在 tsw 任务中的作者按对应文档 §3 的调用约定直接运行 | `review.md`“评审”（默认 Codex，作者为 Codex 时改用 `claude -p`，只指向 CC004） | 同一位置 | T329（F-T325-1）：T325、T331 改了 Claude 评审器与评审器集合，规则未同步；用户 2026-11-22 在 T329 会话确认改法（“A”） |
| 2026-11-22 | live 场景的操作者步骤逐步写明谁做与原因；能确定的步骤由脚本做：`open`（deeplink 打开会话）、`drive`（经本机 workdeck 按账本事件替用户发消息）、`sessions`（列出运行的会话供收尾归档），运行的数据目录以 `permissions.defaultMode: auto` 开始会话；操作者观察改为可选，无人观察时记为未验证；Claude 会话由运行 live 的会话归档 | `test-environments.md`（操作者观察必填、会话只能由操作者在 app 中归档）、`testing-layers.md` 运行方式表 | `test-environments.md` 新增“操作者步骤”（含清点表），其余同一位置 | T340（F-T332-3）：用户要求 live 尽量自动化，只有真的输入才需要用户 |
| 2026-11-25 | surface 层级包括 Dashboard 页面：在无界面的 Edge 或 Chrome 中打开 tsw 生成的页面，由页面内的检查脚本操作与测量；没有浏览器时测试失败，不跳过 | `testing-layers.md`（surface 只有 CLI、MCP、hooks 与插件包结构；页面只做静态断言，浏览器检查本机手动） | 同一位置 | T353：任务验收要求窄屏与宽屏的浏览器测试；CI 的 Windows runner 自带 Edge |
| 2026-11-25 | 测试文件可在模块级写 `pytestmark = pytest.mark.alone`：`tools/gate.py` 不把它分进并行进程，而在该层级的并行进程全部结束后每个文件单独一个进程依次运行；用于驱动有时限的外部程序（无界面浏览器）的测试，现有 `tests/surface/test_dashboard_browser.py` | `ci.md`“运行与工具”（所有测试文件都分给并行进程，只在并行时失败即违反隔离约定） | 同一位置（加一句例外） | T355：合并 T353 后浏览器测试在本机 8 个并行进程下两次超时、单独运行通过；用户 2026-11-25 在 T355 会话要求让它不与其他测试一起跑（M-T355-5） |
| 2026-12-02 | 合并前不再要求分支基于最新 `main`（ruleset `main protection` 的 `strict_required_status_checks_policy` 改为 false）：没有冲突的 PR 直接合并、head 不变不补审；GitHub 报告冲突时才变基并补审；合并后 `main` 的 CI 失败即修复或 revert。worker 说明的“合并”写明仓库不要求同步且没有冲突时不为同步改变 HEAD | `workflow.md`“说明”、`review.md`“合并”（分支须基于最新 `main`） | 同一位置；`plugin/roles/worker.md`“合并” | T390（F-T389-2）：同步 `main` 引起的补审占 T389 统计窗口自评审的 16/87；用户 2026-12-02 同意（M-T389-2），见 [0006](../decisions/0006-merge-without-syncing-main.md) |
| 2026-12-02 | 门禁用时的指标只看 CI，本地慢不算问题；测试等待会发生的事的上限写 CI 上的值并经 `tests/support.py` 的 `slack()` 放大（GitHub Actions 中 1 倍，其他地方 5 倍，`TSW_TEST_TIME_SCALE` 可指定），必须等完的等待与断言的产品时限不放大 | — | `testing-layers.md` 新增“时间与超时”、“编写测试”加一条；`ci.md`“运行与工具”加一条 | T393（F-T389-4）：本机门禁中浏览器等测试因机器忙超时、整轮重跑；用户 2026-12-02 要求本地不管时间、设很大的超时余量，门禁时长只看 CI（M-T389-2）；用户 2026-12-02 在 T393 会话确认文字（M-T393-1，“同意合并”） |
| 2026-12-03 | 设计文档一份 DN 一个 feature，新 feature 新建 DN；文件名、标题、章节与附录的编号规则；设计章节引用由 `tools/docs.py check` 核对能解析；拆分前旧编号的对照表 `docs/design/section-map.md`；`AGENTS.md` 开头不再写死设计文档的编号范围 | `docs.md`“设计文档”（只有分层与命名前缀）；`AGENTS.md` 开头（DN001–DN008） | 同一位置 | T401：用户要求按 feature 拆分设计文档（M-T401-1），2026-12-03 确认拆分计划与规则改动（M-T401-2，“按计划执行”） |
| 2026-12-03 | 宿主集成、会话适配器与评审协议类改动，对应 live 场景在合并前、在最终 head 上用分支构建在真实宿主上运行（`prepare` 把 HEAD 克隆到运行目录的 `build/`，运行的数据目录以它为产品仓库，检查 B1–B4）；插件包与用户设置中的规则合并前验证不了；较大的改动做不到时先以默认关闭的开关合并，合并后在 `main` 上跑通再打开；live 是合并前的最后一步（CI 为绿、评审意见都已解决之后在这个 head 上运行，通过后直接合并）；新增场景 `build-e2e` | `AGENTS.md` 第 4 节（live 在开 PR 之前）、`testing-layers.md`、`workflow.md`（live 在最终 head 上运行，跑不了时写未验证或合并后运行） | 同一位置；`test-environments.md` 新增“分支构建” | T394（F-T389-8）：T371 的 Codex 宿主合并后才在真实宿主上跑 live，发现设计问题后整体撤回，下游 4 个任务返工；用户 2026-12-02 要求把这条放进开发流程（M-T389-2）；用户 2026-12-04 要求 live 放在 CI 全绿、意见处理完之后、跑完直接合并（M-T394-2） |
| 2026-12-04 | Dashboard 浏览器测试经 Playwright for Python（开发依赖、锁定版本）驱动本机 Edge（channel `msedge`，不下载浏览器）；浏览器启动失败、页面报错、检查没有结果时输出原因；Claude 会话的 shell 中直接运行门禁即可，`__COMPAT_LAYER` 使 Edge 重新启动自己的现象与处理写进测试环境 | `testing-layers.md` surface 一行（无界面 Edge 或 Chrome 直接运行） | 同一位置；`test-environments.md` 新增“浏览器测试” | T396（F-T390-1、F-T390-2）：浏览器静默退出时没有诊断；会话 shell 中门禁的浏览器测试失败，只能经 `Start-Process` 运行；用户 2026-12-02 把两条 follow-up 转为本任务 |
| 2026-12-05 | 用户能看到的改动在同一个 PR 中向 `tsw/release_notes.json` 加一条版本说明（中英文各一句，从用户的角度写），该写没写是评审意见；PR 模板加“版本说明”一节 | — | `review.md` 新增“版本说明”、PR 模板；`test-environments.md` 加 `TSW_UPDATE_CHECK=off` | T400：用户 2026-12-02 要求 tsw 提供版本说明，让用户看到更新了什么（见 DN030 §3） |
