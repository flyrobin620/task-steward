# CC033 关闭 Claude app 时自动更新

DN033 在 Claude Code（Windows 上的 Claude app）中的做法。只在 Windows 上实现：其他系统上 Dashboard 常驻服务本来就不能安装（CC022），配置不起作用。

**实测**（T398，2026-12-02，本机）：

- app 是一个 Electron 主进程（`claude.exe`，命令行没有 `--type=`），下面是带 `--type=` 的辅助进程，以及每个已打开的会话一个 Claude Code CLI 子进程（另一份 `claude.exe`，带 `--output-format stream-json`）；tsw MCP server 是 CLI 的子进程。
- 关闭约 9 秒：日志 `main.log` 中 `beforeQuit` → 58 个清理步骤，其中停止各会话（“Stopping N active session(s) on quit”）与结束终端进程树 → `willQuit`。关闭后各会话的 tsw MCP 都已结束。
- 会话的子进程不在 Windows Job 对象中，app 退出时系统不会连带结束它们，只靠 app 自己停止：会话中 Bash 启动的进程（例如门禁）可能留下。
- 重新打开后各会话不自动恢复（日志“Relaunch auto-resume: switched_off … the rest resume when opened”），会话的 CLI 进程要到用户打开会话或它收到消息时才启动（这次 22 分钟后）。最近 4 次关闭到重新打开分别隔 42 秒、73 秒、6 分 17 秒、1 秒。
- 启动第二个 app 实例时，它拿不到单实例锁就立即退出；所以要盯住已经在运行的主进程，不能把任意 `claude.exe` 的退出当作关闭。
- 普通用户可以以 `SYNCHRONIZE` 权限打开 app 主进程并等待它退出（`WaitForSingleObject`），不需要管理员，不用轮询。
- 计划任务启动的进程（Dashboard 常驻服务、workdeck daemon 及其拉起的进程）在计划任务的 Job 对象中，不受 app 关闭影响。
- 没有实测：SessionEnd hook 在 app 关闭时是否触发（不用它：它是会话级的，平时 `/clear`、停止会话也触发，hook 进程又是正被停止的 CLI 的子进程）。

**找 app 主进程**：用 Windows API（ctypes，标准库）列出进程，读每个进程的映像路径与命令行（`NtQueryInformationProcess` 的 `ProcessCommandLineInformation`，同一用户的进程不需要管理员）。主进程是映像名为 `claude.exe`、命令行没有 `--type=` 也没有 `--output-format` 的进程；可能有多个安装，全部等它们退出。找不到时每 15 秒再找一次。判断规则是纯函数，有单元测试。

**会话进程与 worker 进程**：app 退出后，等命令行含 `tsw_launch.py` 与 ` mcp`、且插件副本属于本机 Claude Code 的进程全部退出（至多 60 秒，超过时跳过，原因“会话进程没有结束”）。worker 进程：可执行文件或命令行在 `<数据目录>\work\` 下（不区分大小写，统一分隔符），或命令行含 `tools/gate.py`、`tools\gate.py`、`tools/live.py`、`tools\live.py`；有这样的进程时跳过，原因中列出进程编号与命令行开头。

**计划任务**：Dashboard 常驻服务的任务 XML（CC022）除登录触发器外，加一个时间触发器：`<TimeTrigger>`，`<StartBoundary>` 为登记的时刻，以 UTC 写出并带 `Z`（任务计划程序按系统时区解释不带时区的时间；远程桌面启用时区重定向时系统时区与用户的不同，T398 live 中系统为 UTC、用户为 UTC+8，不带时区的起点让触发器晚了 8 小时），`<Repetition><Interval>PT1M</Interval></Repetition>`（之后每分钟重复、不限期）。不用登录触发器上的重复：任务计划程序只在登录触发器被一次登录触发时才开始它的重复，用户登录之后才登记（或重新登记）的任务一直不重复（T398 live 实测：服务在自动更新后退出，任务的“下次运行时间”为 N/A，直到下次登录都没有重新启动）。多实例策略本来就是 `IgnoreNew`：服务在运行时这些重复触发被忽略；服务退出后至多 1 分钟由计划任务用产品检出的当前代码重新启动。这也让服务崩溃后自己恢复。服务需要重启自己时（自动更新的最后一步，等更新子进程结束之后）直接正常退出，不调用 `schtasks`：现有的重启是 `schtasks /End` 再 `/Run`，由谁运行都不行。服务自己运行时，`/End` 先结束了服务，没有机会再 `/Run`；放在更新子进程里运行（终端 `tsw host update` 的做法）时，子进程是服务启动的、在同一个任务中，`/End` 同样会结束它自己。所以重启交给计划任务的重复触发。

- 旧版本登记的任务没有时间触发器的重复，或时间触发器的起点没有写明时区（T398 之前没有重复，T398 最初的版本把重复放在登录触发器上，之后一版起点不带时区）：守候查询任务 XML（`schtasks /Query /XML`），没有重复触发时不自动更新，`auto_update` 记跳过，原因“Dashboard 服务的计划任务需要重新登记”，并提示在终端运行 `tsw dashboard install` 或 `tsw host update`。`tsw dashboard status` 报告 `task_current`（任务 XML 中有起点写明时区、每分钟重复的时间触发器为 true，否则为 false，未登记为 null）；`update-plan` 在它为 false 时列出 `dashboard_restart`，`tsw dashboard restart`（终端 `tsw host update` 的 `dashboard_restart` 也是它）先按当前定义重新登记（`schtasks /Create /XML … /F`，`tsw dashboard install` 的做法，令牌记录沿用），结果带 `reregistered: true`，再 `/End`、`/Run`。
- `tsw host update --auto` 的 `dashboard_restart` 不 `schtasks /End` / `/Run` 常驻服务：任务需要重新登记时由新代码重新登记（`schtasks /Create /XML … /F` 只更新定义，不结束正在运行的服务与更新子进程），再做 workdeck 部分（CC018 §2）；服务在子进程结束后自己退出，由新的时间触发器重新启动。这让用旧定义登记的机器在第一次自动更新时完成过渡。

**更新子进程**：`<python.exe> -X utf8 -m tsw --home <数据目录> host update --auto --json`，工作目录为产品检出（`python.exe` 取服务解释器同目录的，与 CC018 §2 相同）；子进程的 stdout 与 stderr 写到同目录的 `<键>.auto-update.out` / `.err` 文件而不是管道（快进后由它再启动的新版本进程也继承输出，管道会让超时之后仍等它们结束），结果读 stdout 的最后一个 JSON 对象（某一步失败时退出码为 3，结果仍在 stdout），错误读 stderr 的；子进程 30 分钟没有结束时以 `taskkill /T /F` 结束它和它启动的进程，按失败处理；守候的每一行同时追加到 `%LOCALAPPDATA%\TaskSteward\dashboard\<键>.auto-update.log`（带时间，不随服务重启覆盖：服务自己的日志每次启动覆盖，而自动更新的经过要在重启之后还能看到）。CI 用的 gh 账号按 CC031 的规则选定（服务以用户身份运行，gh 的登录可用）。锁：`%LOCALAPPDATA%\TaskSteward\update-<键>.lock`，终端的 `tsw host update` 也取这把锁（拿不到时报告“另一个更新正在进行”）。中断标记：同目录 `auto-update-<键>.json`，记起止提交与阶段：更新开始时为 `update`，退回在 `git reset --keep` 之前改为 `rollback`。服务启动时 app 没有运行而标记在：阶段为 `rollback` 时不论 HEAD 在哪都再做一次退回（HEAD 已回到起点也可能还没恢复 render 与插件副本）；阶段为 `update` 时 HEAD 未变就删除标记，变了就以 `--no-pull` 补做。退回在 `git reset --keep` 之前取一下更新锁（不等待）：拿不到时（终端的更新正在进行）不动检出，记 `rollback_failed` 并删除标记（与 DN033 一致，退回失败后不再自动尝试，提示用户在终端运行 `tsw host update`）。退回运行的 `--rollback-from` 总是重新 render（新版本的 render 可能写到一半、还没移动 render 记录）。

**出错时继续守候**：处理一次关闭时出现意外的错误，记入守候日志后继续守候下一次关闭，不结束守候线程。`tsw-home.json` 由服务写、由 hook 等读：Windows 在另一个进程打开文件时拒绝替换它、在替换的一刻拒绝打开它，读写都等这一刻过去（至多 5 秒）；读、改、写在数据目录的 `locks/tsw-home.lock` 下串行，每个写入者用自己的临时文件，主会话的提示读出结果并记下 `announced_at` 是同一步，不会盖掉守候同时写入的新结果；T398 的组件测试在并行负载下遇到过这种情况，当时守候线程因此结束。

**不弹出窗口**：常驻服务由 `pythonw` 运行，没有控制台；它启动的控制台程序（守候中的 git、`schtasks`，更新子进程、`taskkill`）各自会打开一个控制台窗口，在屏幕上闪过（T398 live 中用户关闭 app 时看到多个终端窗口）。所以 tsw 运行时启动的每个子进程都带 `creationflags`：当前进程没有控制台时为 `CREATE_NO_WINDOW`（子进程得到一个隐藏的控制台，它再启动的进程沿用这个控制台，也不弹窗），有控制台时（终端、会话的命令行）为 0，子进程共用这个控制台，输出照常到终端（`tsw.winproc.no_window`）。更新子进程的输出写到文件，总是 `CREATE_NO_WINDOW`。单元测试检查 `tsw/` 中每个 `subprocess` 调用都带 `creationflags`（终端运行的 `tsw setup` 除外）。

**app 被重新打开**：更新开始前再看一次 app 主进程；更新结束后，若有 tsw MCP 进程的启动时间晚于更新开始（会话在更新完成前启动、载入了旧的或一半的插件副本），记录中写明“请再完全退出并重新打开一次 Claude app”。

**提示**：主会话的 SessionStart hook（`tsw guard SessionStart`，角色为主会话时）读 `tsw-home.json` 的 `updated`（`via: auto`）与 `auto_update`，在 `additionalContext` 中附一段：自动更新的起点与终点、结果、失败或跳过的原因、下一步（验证并 `update_record`，或请用户在终端运行 `tsw host update`）。提示过的结果记下 `announced_at`，不再重复。

**live 验证**：本任务合并、本机先按现有方式更新到包含本功能的版本并重新登记 Dashboard 任务后，主分支再有一个新提交时：用户完全退出 Claude app → 看服务日志与账本中 `via: auto` 的记录 → 重新打开 app → 主会话的 SessionStart 提示、`whoami` 的 `runtime.commit` 为新提交、`update-plan` 的 `pending` 为空。
