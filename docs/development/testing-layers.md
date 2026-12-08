# 测试层级

写或改测试之前，或决定某个行为需要哪些层级之前，读本文。测试用到的目录、进程环境和 live 运行的隔离
见 [test-environments.md](test-environments.md)。

## 层级

| 层级 | 测什么 | 用什么 | 证据类型 | 在哪里跑 |
| --- | --- | --- | --- | --- |
| `unit` | 纯逻辑：状态迁移与守卫、归约、配置校验、评审预算、模型 ID 规范化等 | 进程内调用，不碰文件系统以外的资源 | 真实 | 本地门禁、CI |
| `component` | 真实文件系统、SQLite、git 与子进程上的行为：账本提交锁、检查点与投影、`rebuild`、备份恢复、写入闸门、worktree 创建；崩溃恢复与并发 | 临时数据目录与临时 git 仓库；多进程用确定性屏障；故障注入点 | 真实；故障注入单独标注 | 本地门禁、CI |
| `surface` | 对外表面：`tsw` CLI、stdio MCP server、hooks、插件包结构、Dashboard 页面 | CLI 作为独立进程运行，分别断言退出码、stdout、stderr；MCP 经真实 stdio 与 JSON-RPC 序列化；hooks 以独立进程读取录制的真实 payload；tsw 生成的 Dashboard 页面由 Playwright for Python（开发依赖）驱动本机的 Edge（channel `msedge`，不下载浏览器）以无界面方式打开，由页面内的检查脚本操作与测量（`tests/surface/test_dashboard_browser.py`；浏览器启动不了、页面抛出错误或检查没有写出结果时失败并给出原因，不跳过；`TSW_TEST_BROWSER` 可指定其他 Chromium 浏览器，见 [test-environments.md](test-environments.md)“浏览器测试”） | 真实（payload 为录制样本；浏览器中的输入事件由脚本发出） | 本地门禁、CI |
| `conformance` | 每类插件接口的一致性套件（DN006 §5.2）：幂等、结果未知时对账、错误码、能力声明 | 对每个插件实现运行同一套件；本仓库之外的平台用 stub 或录制回放替代 | 模拟（stub / 录制回放） | 本地门禁、CI |
| `live` | 真实宿主与真实评审器：Claude 桌面 app 与 GitHub Copilot app 中的主会话与 worker 全流程、`codex app-server`、Copilot CLI 与 `claude -p` 的只读评审 | 本机真实 app、真实 CLI 与模型；隔离的临时数据目录与临时仓库 | 真实 | 只在本机，绝不在 CI |

- 每次汇报都写明运行了哪些层级（数量与结果），以及没有运行的层级和原因。
- 真实、模拟和故障注入的证据分开写。替代外部平台的 stub 或录制回放属于模拟证据，不能写成真实证据。
- 不为本地测试另写一套生产行为的实现（例如假的账本、假的派发器）。测试真实组件，只替换本仓库之外的
  平台：Claude app 的会话工具、`claude`、`codex` 与 `copilot` 命令行、模型调用。
- surface 测试必须经过独立进程和真实序列化；在进程内直接调用命令处理函数属于 unit 测试。
- 每个 use case 需要哪些层级由 [use-cases.md](use-cases.md) 规定。

## live 场景

live 层级调用真实 app 与模型，有费用。Claude app 上的场景需要用户在场：信任新文件夹、在 deeplink 打开的
新会话中点发送只能由用户本人做（新目录的信任确认只能在用户看着时弹出）。其余步骤由脚本与运行 live 的会话
完成，清点见 [test-environments.md](test-environments.md) 的“操作者步骤”。GitHub Copilot app 上的
`copilot-e2e` 复用两个固定的测试文件夹槽位：用户只在第一次登记槽位时确认一次信任，之后的运行不需要用户
（[test-environments.md](test-environments.md)“Copilot app 上的 live”，CP001 §7）。
以下改动必须在合并前、在最终 head 上用分支构建在真实宿主上运行对应场景，并在 PR 中附证据。分支构建由
`prepare` 完成：它把检出的 HEAD 克隆到运行目录的 `build/`，运行的数据目录把它记为产品仓库，运行中的所有
会话（主会话、worker、例行会话）的 hooks 与 MCP 经已安装插件的启动器载入它；用户的数据目录、已安装的
检出与插件不变。`verify` 的检查 B1–B4 核对这几点（[test-environments.md](test-environments.md)）。
live 是合并前的最后一步：CI 为绿、评审通过、每条意见都已回复并解决（PR 可以合并）之后，在这个 head 上
运行，通过后直接合并，不在 live 之后才处理评审意见。为修 live 发现的问题而改变 head 时，补审、等 CI 后
在新 head 上重跑。

| 改动范围 | 场景 |
| --- | --- |
| P1 宿主集成（插件清单、hooks、MCP 注册、角色解析、worker 指令、生成的权限规则） | `host-e2e`：预启动、派发、worker 自评审、会话内提问、worker 合并、提交、编排者验收、取消与恢复 |
| 例行会话与例行表、超时转交、`teams-chat` 渠道（DN014 §3、DN019） | `routine-e2e`：例行会话的启动、分离与定时任务、超时转交与主会话代答、经 Teams 转达与答复登记；空跑不唤醒主会话由主会话的 hook 记录判定（检查 W） |
| 调度租约的交接与唤醒目标（DN010 §3–§4：让出、领取、worker 与例行会话发给持租主会话） | `handoff-e2e`：主会话 A 派发 worker 后让出租约，B 领取；worker 的唤醒消息到达 B 而不是 A，B 按会话 ID 回复 worker |
| worker 登记会话中的需求变更（DN034 §2：hook 记录用户消息、`requirement_change`、T28 后重新交付） | `change-e2e`：主会话技术验收后，用户在 worker 会话中追加要求；worker 引用 hook 记录的原话登记变更（T28），重新评审、合并、提交，主会话从 inbox 得知并再次验收 |
| worker 会话的标题与归档（DN037：`session_check` / `session_record`、例行项 `session-scan`、主会话 Stop hook 的提醒） | `title-e2e`：预启动带“[待命]”前缀的会话派发后去掉它；用户在终端验收后例行会话转告主会话加“[已验收]”前缀；用户改过名的会话取消后照样改名（尽力而为，app 弹出确认，同意或拒绝都记下，T423）；用户归档已取消的任务后主会话按 `sessions.archive_on_archive` 归档其会话 |
| P2 `claude-app` 适配器（会话创建、对账、投递、唤醒） | `host-e2e` |
| P2 评审器适配器（`codex-app-server`、`claude-headless`、`copilot-cli`）或评审协议（DN004） | `reviewer`：每种已实现的评审器在固定样例上各做一次全量评审与一次增量评审，核对只读（目标目录无写入）与输出 schema；未实现的评审器报告为“未验证” |
| GitHub Copilot app 宿主（`tsw/hosts/copilot/`、`copilot-app` 会话适配器、`tools/live/hosts/copilot*.py`） | `copilot-e2e`：App 建 worktree 与登记、绑定、会话内提问与答复、自评审、提交、主会话核验与用户验收、第二个任务、验收后归档（A1–A10），在槽位上无人值守运行 |
| live 的分支构建与隔离（`tools/live.py` 的 `prepare`、检查 B1–B4） | `build-e2e`：主会话与一个 worker 各自报告 MCP 的运行时提交，与构建的提交相同 |
| 发布前 | 全部场景 |

合并前用分支构建验证不了的部分，以及做不到时的处理：

- 插件包本身（`plugin/` 中的 hooks 注册、`.mcp.json`、插件清单、启动器与插件 skill）在会话中是已安装
  的副本，分支构建不改变它：检查 B3 把与已安装副本不同的文件列为未验证。auto 模式规则写在用户设置中，
  同样只在更新已安装的 tsw 之后生效。
- 新增宿主、会话适配器或评审器，或改变现有流程默认路径的较大改动，有部分只能在合并后验证，或因其他
  原因（例如用户不在场）合并前跑不了 live 时，先以默认关闭的开关合并：开关关闭时行为与合并前相同。
  合并后更新已安装的 tsw，在 `main` 上跑通对应场景，再用另一个 PR 打开开关。
- 其他改动跑不了时，PR 中把对应层级写为“未验证”并说明原因，在合并后的 `main` 上运行
  （[workflow.md](workflow.md)“合并后 live”）；需要用户确认的合并不能以此跳过。

运行方式：

| 场景 | 命令 | 用户 |
| --- | --- | --- |
| `reviewer` | `python tools/live.py reviewer` | 不需要；结束时自动清理线程 |
| `host-e2e` | `python tools/live.py host-e2e prepare`；按运行目录中的 `OPERATOR.md`：`open` 打开链接、后台运行 `drive`，再 `python tools/live.py host-e2e verify <runId>` | 需要：在 `repo/` 与 `home/` 两个由链接打开的会话中点发送并信任文件夹；回答问题、验收、转任务由 `drive` 经 workdeck 替用户发送 |
| `routine-e2e` | `python tools/live.py routine-e2e prepare`，按 `OPERATOR.md` 在 app 与 Teams 中操作，再 `python tools/live.py routine-e2e verify <runId>` | 需要：在链接打开的主会话中点发送、在 Teams 自聊中以任务 ID 开头回复、看卡片是否分行；取消由 `drive` 发送 |
| `handoff-e2e` | `python tools/live.py handoff-e2e prepare`，按 `OPERATOR.md`：`open` 打开链接、后台运行 `drive`，再 `python tools/live.py handoff-e2e verify <runId>` | 需要：在链接打开的两个主会话（B 由 `drive` 在 A 让出后打开）中点发送；其余消息由 `drive` 发送 |
| `change-e2e` | `python tools/live.py change-e2e prepare`，按 `OPERATOR.md`：`open` 打开链接、后台运行 `drive`，再 `python tools/live.py change-e2e verify <runId>` | 需要：在 `repo/` 与 `home/` 两个由链接打开的会话中点发送并信任；追加要求与验收由 `drive` 发送 |
| `title-e2e` | `python tools/live.py title-e2e prepare`，按 `OPERATOR.md`：`open` 打开链接、后台运行 `drive`，再 `python tools/live.py title-e2e verify <runId>`（在场观察时加 `--observed`） | 需要：在链接打开的会话中点发送并信任、在侧栏手动改一个会话的标题、在 Claude 之外的终端运行 `tsw task accept`；取消与归档 T002 由 `drive` 发送 |
| `build-e2e` | `python tools/live.py build-e2e prepare`，按 `OPERATOR.md`：`open` 打开链接、后台运行 `drive`，再 `python tools/live.py build-e2e verify <runId>` | 需要：在 `home/` 由链接打开的主会话中点发送并信任；取消 T001 由 `drive` 发送 |
| `copilot-e2e` | 一次：`python tools/live.py copilot-e2e slots setup`；每次：`python tools/live.py copilot-e2e run --yes`（准备、接线、建主会话、`drive`、`verify`、收尾一次做完，可在后台运行） | 只在 `slots setup` 时：在 App 中确认两个槽位的信任；之后不需要 |
| 收尾 | 启动了例行会话的场景先 `python tools/live.py <场景> retire-routine <runId>`（给例行会话发消息后加 `--wait`）；`python tools/live.py <场景> sessions <runId>`，运行 live 的会话归档列出的会话，再 `python tools/live.py cleanup <runId> --archived <会话 ID>…`，`python tools/live.py discard <runId>` | 不需要：用户设置中加入 `python tools/live.py auto-mode-rule` 打印的规则之后（一次）；没有加时，在收尾前于运行 live 的会话中明确同意归档本运行的会话 |

`verify` 逐项核对隔离账本中的事件（场景定义的 `checks`），把结果写进运行目录的 `result.json` 与可附在
PR 中的 `evidence.md`，并分开标注模拟部分（GitHub 替身）。

## 编写测试

- 竞争的操作先全部启动再一起等待；冲突后从存储中读回权威状态。
- 不在固定延迟后断言。用带截止时间的轮询，或确定性屏障与可控时钟。
- 等待一件会发生的事（子进程、服务器、浏览器或线程结束、回答到达）的上限写 CI 上的值，经
  `tests/support.py` 的 `slack()` 放大，见下一节。
- 不重试失败的断言直到通过。修好不稳定的测试，或带负责人、issue 与到期日隔离；被隔离的测试不能是
  某个必需层级的唯一覆盖。
- 测试自己创建临时目录、git 仓库和数据，不依赖其他测试的残留，也不依赖执行顺序。
- 故障注入点由核心代码提供，只在测试环境变量开启时生效，关闭时不改变任何行为。
- 断言 use case 承诺的输出（账本事件、投影、文件、退出码），不只断言“成功”。

## 按宿主组织测试（DN049 §3.8）

- 只测某个宿主的测试放在 `tests/<层级>/hosts/<宿主>/`（宿主名中的 `-` 写作 `_`，如 `claude_code`），
  录制样本与夹具放在 `tests/fixtures/<宿主>/`；与宿主无关的测试留在 `tests/<层级>/`。
- 核心为第二个宿主增加的能力，用假宿主插件 `tests/fixtures/fake_host/` 测试（经 `TSW_PLUGINS` 加载，
  它替代的是宿主平台，核心是真实的）；一致性套件按插件注册表中的每个宿主集成与会话适配器参数化，
  新插件注册后自动纳入。
- `tests/fixtures/claude/golden/` 是 Claude 宿主在 T405 之前的输出（render 的文件、安装步骤、
  `attempt_start`、例行会话与备用会话的指令、各角色的 `tools/list`、会话链接）；
  `tests/component/hosts/claude_code/test_claude_golden.py` 逐字节比较。核心改造中它不得修改，需要修改即
  说明 Claude 的行为变了，先说明原因并取得用户确认。
- `TSW_TEST_TRACE=<目录>` 让每个测试把进程内看到的 hook 输出、工具结果与 MCP 结果写进该目录（路径换成
  占位符），改动前后各跑一次比较，用来证明某个宿主的行为没有变；默认关闭。
- live 场景的 JSON 带 `host`（默认 `claude-code`）；`tools/live.py` 加载 `tools/live/hosts/<宿主>.py`，
  驱动定义了 `run(argv)` 时整个场景由驱动运行。

## 时间与超时

- 门禁运行时间的指标只看 CI 上的用时。本地门禁慢（机器忙、几个门禁同时运行）不算问题，不为本地
  用时改测试或门禁；本地只要求不因为慢而失败。
- 等待一件会发生的事的上限（子进程与浏览器的 `timeout`、`join`、`Event.wait`、HTTP 与 socket 的
  超时、带截止时间的轮询）写 CI 上的值，经 `slack()` 放大：GitHub Actions 中为 1 倍（CI 上的值不变），
  其他地方（本地门禁）为 `LOCAL_TIME_SCALE` 倍；环境变量 `TSW_TEST_TIME_SCALE`（至少 1）在任何地方
  指定倍数。
- 不放大：必须等完的等待（确认没有更多消息到达、被占用的锁拒绝获取）与测试断言的产品时限（例如
  连接在约两秒内被断开、进程树在限定时间内结束）。放大它们会削弱检查，而不只是留出余量。
