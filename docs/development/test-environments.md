# 测试环境与隔离

创建、修改或清理测试用到的数据目录、git 仓库、子进程环境，或修改 live 场景脚本之前，读本文。

## CI 层级（unit / component / surface / conformance）

- 每个测试有自己的临时数据目录（`TSW_HOME`）和临时 git 仓库。测试夹具在创建时检查 `TSW_HOME` 位于
  本次运行的临时根目录下，否则立即失败。
- 启动子进程时使用干净的环境：
  - 删除继承的 `CLAUDE*`、`ANTHROPIC*`、`CODEX*` 变量（PoC 发现宿主变量会改变 `claude` 命令行的认证
    行为）；
  - 把 `HOME`、`USERPROFILE`、`CLAUDE_CONFIG_DIR`、`CODEX_HOME` 指向临时目录，确保读不到用户真实配置；
  - 需要会话 ID 等宿主变量时由测试显式设置（例如 `CLAUDE_CODE_HOST_SESSION_ID`）；
  - 设 `TSW_UPDATE_CHECK=off`：测试中的主会话调用 `attention` 时不启动新版本检查（DN030 §3.2），不会对本仓库的
    检出 `git fetch`；新版本检查的测试自己去掉它，检查的是复制出来的产品检出与本地的裸仓库。
- 不联网，不调用模型，不访问 GitHub。临时 git 仓库没有远端，测试中不执行 push。
- MCP server 与 hooks 走 stdio，不占用端口；需要端口时动态分配，不用固定端口。
- 并发运行的测试不共享进程级环境变量、锁文件或数据目录。
- 测试进程不刷盘：`tests/conftest.py` 把 `os.fsync` 换成空操作，并给每个 SQLite 连接设
  `synchronous = OFF`。刷盘只在机器断电时才有区别，测试不模拟断电；而几个并行的测试进程同时刷盘时，
  CI runner 上每次刷盘要排队等磁盘（T317 实测慢约 30 倍）。这替换的是平台的落盘保证，tsw 的代码路径
  照常运行；测试启动的子进程（`tsw`、MCP server、hooks）照常刷盘。
- 录制的平台样本（hooks payload、`codex app-server` JSON-RPC 记录、`get_session` 回执）放在
  `tests/fixtures/`，提交前去除会话 ID 以外的个人信息（用户名、本机路径、主机名）。

### 浏览器测试

- `tests/surface/test_dashboard_browser.py` 经 Playwright for Python 启动本机的 Edge（channel `msedge`）：
  不运行 `playwright install`，不下载浏览器；CI 的 Windows runner 自带 Edge。`TSW_TEST_BROWSER` 指定
  其他 Chromium 浏览器的可执行文件时用它。Playwright 只是开发依赖（`requirements-dev.txt`），`tsw/` 不导入它。
- 浏览器的 profile 在 Playwright 的临时目录中；它的环境是测试的环境，只有 `HOME`、`USERPROFILE`、
  `LOCALAPPDATA`、`ProgramFiles` 用测试改动之前的值：Edge 只在 profile 不是它的默认目录时允许 Playwright
  的调试管道，而 CI runner 上这些变量指向测试目录时它判断不了默认目录，以“DevTools remote debugging
  requires a non-default data directory”退出。
- 浏览器启动不了时，测试输出 Playwright 的报错：浏览器的退出码与它的输出（`Browser logs`）；页面抛出的
  错误、检查脚本在时限内没有写出结果时，输出页面错误与最后的控制台消息。
- Claude 会话的 shell 中可以直接运行 `python tools/gate.py`。进程环境带有 Windows 兼容层变量
  `__COMPAT_LAYER`（例如 `RunAsInvoker`）时，Edge 会去掉它重新启动自己，最初的进程立即以 0 退出、没有
  输出；直接运行 `msedge --headless --dump-dom` 因此什么也得不到（T390 中会话 shell 的现象，T396 复现）。
  Playwright 启动 Edge 时带 `--edge-skip-compat-layer-relaunch`，不受影响，
  `test_edge_starts_under_a_compatibility_layer` 在设置了这个变量的环境中启动 Edge 核对这一点。手动
  运行浏览器时先去掉这个变量（PowerShell 不把它传给子进程，所以经 `Start-Process` 运行时正常）。

## live 层级

入口是 `python tools/live.py`，场景定义在 `tools/live/scenarios/*.json`（`useCases`、检查项、模型调用上限、
操作步骤）。

- 每次运行有一个运行 ID：`live-<时间戳>-<随机后缀>`。运行目录默认在 `.local/live/<runId>/`（不提交），
  可以用 `--runs-dir` 或 `TSW_LIVE_RUNS` 放到别处，但不能放在启动它的会话的数据目录（`TSW_HOME`）之中：
  在那里打开的会话会读到该数据目录的 `CLAUDE.md`，就不再隔离（`live.py` 拒绝这样的位置）。运行目录中放：
  - `home/`：本次运行专用的数据目录；
  - `build/`：本次运行的分支构建，是启动它的检出在 HEAD 的克隆（下面“分支构建”一条）；
  - `repo/` 与 `origin.git/`：本次运行专用的临时目标仓库，唯一的远端是同一运行目录中的裸仓库；
  - `bin/gh`：GitHub CLI 的替身（`tools/live/gh_stub.py`），在 `origin.git` 上模拟 PR 与 squash 合并，
    状态在 `gh-state.json`，调用记录在 `gh-log.jsonl`。经替身得到的 PR 与合并是模拟证据；
  - `manifest.json`：本次运行创建的每个会话、线程、目录；`result.json` 与 `evidence.md`：检查结果
    （`evidence.md` 已去除本机路径与用户名，可附在 PR 中）；`hook-payloads.jsonl`：真实 app 发出的 hook
    payload（可去除个人信息后作为 surface 测试的录制样本）。
- 宿主会话的隔离：用户设置给每个 Claude Code 会话 `TSW_HOME`。`host-e2e` 用
  `tsw init --claim-sessions` 建运行的数据目录：在其中工作的会话（主会话与 `work/` 下的 worker）一律使用
  它，不看 `TSW_HOME`，执行目录里因此不需要任何设置文件。只有运行的数据目录本身（主会话所在、操作者打开
  时就要信任的文件夹）写 `.claude/settings.local.json`：挂上记录 hook payload 的钩子，让本检出的 hooks
  守卫宿主插件缓存副本还看不到的工具（例如定时工具），并以 `permissions.defaultMode: auto` 让在那里打开的
  会话以 auto 模式开始（deeplink 设不了权限模式；检查 A 从第一条用户消息的 hook payload 核对）。worker 会话找到运行时靠真实数据目录记录的
  `product_repo`，所以 `prepare` 先检查那个检出已认识 `claim_sessions`，否则拒绝（worker 会落到真实数据
  目录）。tsw 不在执行目录中写
  任何设置，worker 的放行来自用户设置中的 auto 模式规则（与真实数据目录相同）。Claude 桌面 app 对带
  `.claude/settings.local.json` 的文件夹（即使只有 `env` 与 `hooks`）会再次要求信任（2026-11-09 live 实测，
  确认框写明 “Execution allowed by: .claude/settings.local.json”），所以执行目录必须没有这个文件；运行中
  worker 会话创建时是否弹出信任确认，就是“新任务不弹信任确认”的检验。在场的操作者把观察到的信任确认与
  权限拦截在 `verify` 时用 `--trust-prompted` / `--blocked` 记下（操作者观察，不是自动检查）；无人观察时
  不带这些参数，对应检查记为未验证。项目
  设置里的 `env.PATH` 到不了会话的 shell，所以任务书用完整路径调用 `bin/gh`（hooks 仍按程序名 `gh`
  检查合并授权与目标仓库）；替身还模拟主分支上合并提交的 CI（`gh run list --commit`，结论为
  `success`，模拟证据）。
- 分支构建（T394）：`prepare` 先拒绝已跟踪文件有未提交改动的检出（构建的是提交）与设置了 `TSW_REPO`
  的环境（启动器先用它，会话就会绕过构建），再把 HEAD 克隆到
  `build/`，并用它运行 `tsw init --claim-sessions` 与 `tsw host render`：运行的数据目录记下的
  `product_repo` 就是 `build/`。已安装插件的启动器（`plugin/bin/tsw_launch.py`）先找认领会话目录的数据
  目录，再载入它的 `product_repo`，所以运行中每个会话（主会话、worker、例行会话）的 hooks 与 MCP 都运行
  分支，用户的数据目录、已安装的检出与插件不变。`tsw host render` 平常还会运行 Claude Code 的插件更新；
  live 给 tsw 的子进程把插件缓存目录（`CLAUDE_CODE_PLUGIN_CACHE_DIR`）指到运行目录中，在那里找不到安装
  记录，就不会更新用户已安装的插件。插件包本身（`plugin/` 中的 hooks 注册、`.mcp.json`、插件清单、启动器
  与插件 skill）仍是已安装的副本；`plugin/roles/worker.md` 由 render 从构建写进运行的数据目录，不受影响。
  各场景的 `verify` 都核对：
  - B1：运行的数据目录的 `product_repo` 是 `build/`，它的 HEAD 是准备时检出的 HEAD；
  - B2：`build/` 中有准备之后生成的 tsw 字节码，即会话的 hooks 或 MCP 从构建载入了 tsw（live 自己的 tsw
    子进程不写字节码；本环境设置了 `PYTHONDONTWRITEBYTECODE` 时记为未验证）；
  - B3：构建的 `plugin/`（角色说明除外）与会话所用的已安装插件副本相同。副本目录以它的来源提交命名，
    会话的 `whoami` 把目录名报告为 `runtime.plugin_version`；live 工具不读 `~/.claude` 去看副本本身。
    有会话的报告（`build-e2e`）时按它比较，不同时把没有经本运行验证的文件列为未验证；没有报告时只能按
    真实数据目录 `tsw-home.json` 的 `rendered` 提交推断（render 在尝试更新插件之前就记下它），记为未验证
    并列出推断不同的文件；
  - B4：准备时的 `host render` 没有运行插件更新、没有看到任何安装记录，真实数据目录的 `rendered` 提交与
    已安装检出的 HEAD 在准备与 `verify` 时相同。

  `build-e2e` 另外让主会话与 worker 各自调用 `whoami`，把 MCP 返回的 `runtime.commit` 与
  `runtime.plugin_version` 记进 `progress_note`，`verify` 核对运行时就是构建的提交（检查 M1、W1），
  B3 用报告的插件副本。用户终端运行的 tsw 命令带 `-B`，不往构建里写字节码。`discard` 删除运行目录时一并删除构建。
- 先写清单再创建：每个会话或线程在请求创建前以“可能已提交”状态写入清单，拿到回执后更新。结果未知时
  按清单中的会话名或线程名对账，不重复创建。
- 运行结束时（包括失败）清理清单中的条目：归档本次创建的 Claude 会话与 Codex 线程，并用
  `get_session` / `thread/list`（已归档）读回确认。Claude 会话由运行 live 的会话用宿主的会话工具归档：
  `live.py <场景> sessions <runId>` 列出在运行目录中工作的会话（并把清单还没有的补记进去），对每个未归档
  的会话 `archive_session`，读回后用
  `live.py cleanup <runId> --archived <会话 ID>` 记入清单；Codex 线程由 `cleanup` 归档并读回。进程退出、
  `finally` 执行或一次空列表都不等于清理完成；无法确认的条目报告为清理失败，并给出剩余对象。清理完成
  后才能用 `live.py discard <runId>` 删除运行目录。
- 例行会话带着会话内的定时任务，app 不让会话工具直接归档它（“still has live work”）。收尾时先
  `live.py <场景> retire-routine <runId>`：它在隔离数据目录中关闭例行会话并给出例行会话的 ID；运行 live
  的会话给它发消息“运行 routine_board”，它删除定时任务并告诉隔离的主会话，主会话归档它（CC019 §5）；
  再 `retire-routine <runId> --wait` 等到账本中有 `routine.archived`。超时时按它的提示由运行 live 的会话
  自己归档并登记。
- 运行 live 的会话归档本运行的会话、给例行会话发那一条消息，在 auto 模式下由分类器判断。`archive_session`
  自己的说明是“只在用户明确同意归档某个会话之后调用”；分类器把用户在本会话中没有要求的归档判为越权：
  T341 的 worker 归档 `repo/` 信任会话被拒（[Unauthorized Access]），归档本运行的主会话被拒
  （[Unsanctioned Communication]）；T340 的 worker 归档主会话与 worker 放行；T345 中用户在本会话说“允许”
  之后，归档本会话启动的探测会话放行（实测）。由此推断：放行取决于会话记录中有没有用户本人的授权，
  worker 的任务书不是用户的话；同一动作在不同运行中结果不同（推断，没有逐项实测）。所以开发者在自己的
  用户设置中加入 `python tools/live.py auto-mode-rule` 打印的规则“TaskSteward Live Cleanup”（用户设置的
  `autoMode.allow`；live 工具不写 `~/.claude`）：它只覆盖 `sessions` 为本运行列出、目录在本运行目录中的
  会话的归档，以及按 `retire-routine` 给本运行例行会话发的那一条消息。没有加规则时，运行 live 的会话在
  收尾前请用户在本会话中明确同意归档本运行的会话，分类器仍拒绝时由用户在侧栏归档。T345 的 host-e2e
  在用户加入这条规则后运行：运行 live 的 worker 会话归档 `repo/` 信任会话、主会话与两个 worker 都放行，
  例行会话由本运行的主会话在它删除定时任务后归档，用户在收尾中没有操作（实测）。
- 只处理清单中的对象，绝不归档、停止或修改清单之外的会话、线程和目录。
- live 运行不使用用户真实的数据目录，不连接真实业务仓库，不向任何网络远端推送。
- 费用：`reviewer` 场景每次运行的模型调用次数写在场景定义中；超出时停止并报告，不自动重试。
  `host-e2e` 的会话与评审轮次上限也写在场景定义中，报告附费用估算。

### Copilot app 上的 live（`copilot-e2e`）

GitHub Copilot app 的场景由 `tools/live/hosts/copilot.py` 驱动（设计与实测见 CP001 §6、§7）。App 按项目
（即文件夹路径）保存信任，所以 `copilot-e2e` 复用两个固定路径的测试文件夹**槽位**，用户只在第一次登记时
确认一次信任：

- 槽位根目录缺省为 `%LOCALAPPDATA%\tsw-live\copilot-slots`（`--slots-dir` 或 `TSW_LIVE_SLOTS` 改到别处，
  与运行目录一样不能在启动它的会话的数据目录之中）。其中 `home/` 是文件夹项目，作运行的数据目录；
  `repo/` 是仓库项目，作测试仓库。`origin.git/`、`build/`、`slots.json` 与每次运行的 `runs/<runId>/`
  （清单、`drive.jsonl`、`result.json`、收尾时复制的账本 `archive/`）不是 App 项目。
- 一次性：`python tools/live.py copilot-e2e slots setup`。它建一个**启动器** chat（不属于任何项目，tsw 的
  hooks 把它解析为无角色），请它用 `add_repository` 登记两个槽位，再在两个项目中各建一个信任会话；用户在
  App 中确认信任卡片后，`setup` 读回会话状态、记下登记完成并归档信任会话。App 中移除了项目、删除了槽位
  目录或 App 升级后重新要求信任时，再运行一次。
- 每次：`python tools/live.py copilot-e2e run --yes`（也可以逐步运行 `prepare --slots`、`wire`、`start`、
  `drive`、`verify`、`finish`）。`prepare` 先核对两个项目仍按原路径登记、启动器存在、槽位项目中没有未归档
  的会话（上一次运行的会话仍指向同一个数据目录路径，被唤醒时会在新的账本中行动；`--archive-leftovers`
  请启动器归档），再原地重置：`home/` 清空后重新 `tsw init`；`repo/` 回到固定的基线提交（作者与时间固定，
  每次是同一个提交）、删除其他分支与 App 留下的引用，`origin.git` 重建；`build/` 移到当前 HEAD，路径不变。
  测试仓库的项目 ID 直接写进配置的 `host_project`。同一组槽位同时只有一个运行：`prepare` 原子地创建
  `slots.lock`，`finish` 删除；不持有槽位的运行只能 `verify`，改动槽位的步骤一律拒绝。
- 用户的消息不经 workdeck：App 自带的命令行（`%LOCALAPPDATA%\Programs\GitHub Copilot\github.exe`，
  `TSW_LIVE_GITHUB` 可指定别的）的 `session send` 把消息作为用户的话送进会话。命令行不能在本地项目中建
  会话，也不能归档会话，这两件事由启动器按 `live.py` 写好的指令做，结果用 `project list`、
  `session list/status` 读回核对，不看它的回答。`drive` 按场景的 `drive` 规则发消息，只发给两个槽位项目中
  未归档的会话，目标忙时等它的下一轮；输出不是 App 的投递回执时停下、不重发；会话出现仓库信任卡片时停下
  （退出码 2，记为 `needs-user`）。`verify` 的 `unattended` 列出 drive 发出的消息（`delivered`）、drive 是否
  完成（`finished`）与需要用户的记录（`needsUser`）：`finished` 为 true 且 `needsUser` 为空，这次运行才是
  无人值守。
- 接线是用户级的（`~/.copilot/hooks` 与 `mcp-config.json`）：运行期间本机所有 Copilot 会话都经过本运行的
  hooks，所以每次运行接线、`finish` 拆线并放回原有配置，不在两次运行之间保留。`start` 等账本中出现主会话的
  租约（它的 SessionStart hook 领取），没有时报告 hooks 没有生效。
- 测试与工具不读 App 的数据库与会话记录；App 的状态只来自它的命令行。会话的对话会出现在 GitHub 的只读
  镜像中（CP001 §3.3），不要在场景中放私有内容。

### 操作者步骤

需要操作者的场景（`host-e2e`、`routine-e2e`、`handoff-e2e`、`change-e2e`、`title-e2e`）在场景定义的
`operator` 中逐步写明谁做：`user`（只有用户本人能做，`why` 写明原因）、`session`（运行 `live.py` 的会话）、
`script`（`live.py` 的命令）。确定的步骤由脚本做，不交给模型判断；`prepare` 生成的 `OPERATOR.md` 先列用户
要做的步骤与原因，再列会话与脚本做的事。替用户做事的手段：

- `live.py <场景> open <runId> <链接>`：用 deeplink（`claude://code/new?folder=…&q=…`）在 app 中打开以运行
  目录中的文件夹为目录、第一条消息已填好的新会话，用户只需点发送（首次打开时信任文件夹）。app 的
  `code/new` 只读 `q`（或 `prompt`）、`folder`、`file`、`environment`、`runner_pool`：不能设权限模式，也
  不会自动发送（桌面 app 6.28899 的链接处理代码，2026-11-22 核实）。
- `live.py <场景> drive <runId>`（在后台运行）：按场景的 `drive` 规则，在账本出现规则等待的事件后，经本机
  workdeck 把场景写好的话发到本运行的会话（回答问题、验收、追加要求、派发与暂停等），或打开下一个链接。
  workdeck 发来的消息就是用户本人的话（DN008 §2、DN018 §4），其他会话发的消息不是，所以不能改由会话的
  `send_message` 代发。drive 每发一条消息都启动一个只在本机回环地址上服务（`--no-gateway`，不登录、不连
  网关）、只允许给目标会话投递（`messaging.allowSessions`）的 workdeck 守护进程，并核对目标会话在运行目录
  中工作；投递结果未知时不重发（与 workdeck 门户相同），停下并报告。记录在运行目录的 `drive.jsonl`。
- `live.py <场景> sessions <runId>`：经同样的只读守护进程（不允许投递给任何会话）列出在运行目录中工作的
  会话：会话 ID、角色、状态、权限模式与标题；用于找到信任用的会话、核对权限模式与收尾归档。
- live 工具不读会话记录（`~/.claude` 中的 transcript）：测试与工具不读 `~/.claude`，在 auto 模式下读取
  其他会话的 transcript 也会被分类器拒绝（2026-11-22 实测）。只显示在 app 或 Teams 界面上的现象仍是
  操作者观察，无人观察时记为未验证。

清点（T340；“之前”指 T332 的两次 `host-e2e` 运行与各场景原来的 `OPERATOR.md`）：

| 场景 | 步骤 | 之前 | 现在 | 方法 | 不能自动化的原因与出处 |
| --- | --- | --- | --- | --- | --- |
| host、change、title | 信任 `repo/`（新建会话、选文件夹、发送、信任） | 用户全部手动 | 用户点发送并信任 | `open trust` | 信任确认是宿主要求用户本人的动作；deeplink 不自动发送（同上） |
| host、change、title | 归档信任用的会话 | 用户 | 运行 live 的会话 | `sessions`、`archive_session` | — |
| 全部 | 新建主会话、把权限模式设为 auto、发出第一条消息 | 用户全部手动 | 用户点发送（首次打开时信任） | `open main`；`permissions.defaultMode` | 主会话的第一条消息必须是用户的话：`start_session` 建的会话，第一条消息来自启动它的会话（CC010 §3、DN008 §2）；deeplink 不自动发送 |
| host | 回答 T001 的问题 | 用户点按钮 | drive | workdeck | — |
| host | 派发、暂停、恢复、取消 T003 | 用户在主会话中说 | drive | workdeck | — |
| host | 验收、把 follow-up 转成任务 | 用户（T332 第一次从 workdeck 门户发） | drive | workdeck | — |
| change | 在 worker 会话中追加要求；再次验收 | 用户 | drive | workdeck | — |
| handoff | 让 A 让出租约；在 worker 中“现在提问”；取消 T001 | 用户 | drive | workdeck | — |
| handoff | 新建主会话 B | 用户全部手动 | drive 在 A 让出后打开链接，用户点发送 | `open`（drive 规则） | 同“新建主会话” |
| routine | 不回答、等待超时 | 用户等待 | 用户等待（无需操作） | — | 这一步要验证的就是没有人回答 |
| routine | 在 Teams 自聊中回复 | 用户 | 用户 | — | 例行会话读取的是用户自聊中的新消息；由会话经 WorkIQ 代发需要用户另行同意，未固化 |
| routine | Teams 卡片是否分行显示（`--card-multiline`） | 用户观察 | 用户观察 | — | 只能在 Teams 客户端中看到 |
| title | 在 Claude 之外的终端运行 `tsw task accept` | 用户 | 用户 | — | `user-cli` 渠道的含义就是用户本人的终端（G-USER），由会话或脚本代为运行就不是 |
| title | 在侧栏手动改 T002 的标题 | 用户 | 用户 | — | 要验证的是主会话认出用户亲手改的标题；由会话代改测的就不是这条路径 |
| title | 在主会话中取消、归档 T002 | 用户 | drive | workdeck | — |
| routine | 在主会话中取消 T001、T002 | 用户 | drive | workdeck | — |
| title | 侧栏标题与改名确认（`--observed`） | 用户观察，必须填写 | 可选；无人观察时检查记为未验证 | — | 改名确认只显示在 app 界面上 |
| host、routine、handoff、change | 信任确认、权限确认与分类器拒绝（`--trust-prompted`、`--blocked`） | 用户观察，必须填写 | 可选；无人观察时检查记为未验证 | — | 只显示在 app 界面上，live 工具不读 transcript；无人值守时信任与权限确认会让会话停住，由账本检查间接覆盖 |
| copilot | 添加 `home/`、`repo/` 为项目，新建主会话并发第一条消息 | 用户（每次运行） | 启动器 chat（`slots setup` 登记一次；每次运行建主会话） | `github chat new`、`session send` 给启动器 | — |
| copilot | 确认仓库与文件夹的信任 | 用户（每次运行） | 用户，只在 `slots setup` 时一次 | — | 信任卡片只能由用户确认（CP001 §3.2 第 2 项）；槽位复用同一项目，信任保留 |
| copilot | 派发、答复 T001、验收、派发 T002、开启验收后归档 | 用户或运行 live 的会话手动发 | `drive` | `github session send` | — |
| copilot | 归档本运行的会话、拆线 | 用户与运行 live 的会话 | `finish` | 启动器 `archive_session`、`unwire` | — |
| 全部 | `verify`、`cleanup` | 运行 live 的会话（用户提供观察） | 运行 live 的会话 | `live.py` | — |
| 全部 | 归档本次运行的会话 | 用户 | 运行 live 的会话 | `sessions`、`archive_session`（归档主会话时连带归档它启动的 worker） | — |
| 启动了例行会话的场景 | 归档例行会话 | 用户（侧栏） | 运行 live 的会话与隔离的主会话 | `retire-routine`（关闭例行会话、等 `routine.archived`）；例行会话按 `disarm` 删除定时任务后由主会话 `archive_session` | 带定时任务时 app 拒绝 `archive_session`，删除后放行（T345 实测） |
