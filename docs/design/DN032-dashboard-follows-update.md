# DN032 workdeck 拉起的 Dashboard 跟上更新

用户 2026-11-30 接受主会话的建议，把 T368 的 F7 与 F-T375-3 合成本任务：tsw 更新后，经 workdeck 打开的 Dashboard 要用上新代码，workdeck 中的插件条目要与当前 manifest 一致；不论本机是否经 `tsw setup` 安装都要适用。

**2026-11-30 实际遇到的问题**（T375、T376 的合并后实测因此失败了好几次）：

1. 更新中的 `dashboard_restart`（`tsw dashboard restart`）只重启常驻服务。workdeck 按 manifest 的 `spawn` 拉起的那个 Dashboard 进程（DN018 §3 第 2 条）照旧运行旧代码，手机经 workdeck 看不到新功能。
2. `workdeck plugin add http://127.0.0.1:<端口>/ --replace` 在条目没变时只报告 “config unchanged”，不重启插件。
3. 结束 workdeck 拉起的 Dashboard 进程后，workdeck 不会重新拉起，门户中的插件停在 `error … exited with …`。
4. workdeck 没有只重启一个插件的办法，只能重启整个 daemon：这会断开门户中所有会话的连接，主会话做时被 auto 模式拦下，要用户同意；还出现过两个 daemon 同时运行。
5. 本机的 tsw 不是由 `tsw setup` 安装的，`update-plan` 只按安装记录判断 workdeck 中的条目是否过期（DN030 §1 表中 `install` 一行），查不出缺 `files`、`senders` 的旧条目。

**目标**：更新之后，(a) workdeck 中本数据目录的插件条目等于按当前检出生成的 manifest；(b) workdeck 拉起的 Dashboard 运行产品检出的当前提交。两者都由更新流程中已有的“重启 Dashboard”一步完成并由 `update-plan` 核对；不重启 workdeck daemon，不结束任何进程，不依赖安装记录。

**workdeck 要改的**（通用能力，不认识 tsw，workdeck 决定 0030；具体写进 workdeck 的 DN005 §11 与 DN011，按 workdeck 仓库的规则评审与合并）：

| 编号 | 改动 | 解决 |
| --- | --- | --- |
| W1 | `spawn` 的插件进程在 daemon 没有要停止它时退出，daemon 自动重新拉起：等待从 1 秒起每次加倍、至多 60 秒，进程连续运行 60 秒后清零；等待期间门户照常显示状态与最近一次退出码。拉起时在进程环境中设 `WORKDECK_PLUGIN_RESPAWN=1`，让插件知道自己退出后会被重新拉起；`url` 插件不重新拉起 | 问题 3（进程崩溃或被结束后自己恢复） |
| W2 | 新命令 `workdeck plugin restart <id>`：请运行中的 daemon 只重启这一个插件（`spawn` 的结束进程再拉起，`url` 的重新登录），等它 `ready` 或报错（至多 30 秒），退出码反映结果；不改配置，不重启 daemon | 问题 2、4 |
| W3 | 配置变化只重启变化的插件：`plugin add` / `remove` 写入配置后，运行中的 daemon 自己应用：同一 `id` 下内容变化的条目只重启这一个插件并用上新字段（`files`、`senders` 等），其余不动。新增或删除插件、标签端点变化（daemon 启动时接好）仍重启 daemon（少见，tsw 的更新不涉及） | 问题 4（改条目不再打断门户中的会话） |
| W4 | `workdeck plugin list --json`：每个条目与 `workdeck.json` 中相同的字段，加上 daemon 报告的运行状态：`state`、`error`、`startedAt`，以及实例的上游地址 `upstream`（只有协议、主机与端口，不含令牌）。形如 `{"daemon": {"running", "why", "capabilities"}, "plugins": [{"entry", "status"}]}` | 问题 5（tsw 不读 workdeck 的配置文件就能核对条目与实例） |

W2、W3 需要命令行与运行中的 daemon 通信；service 模式的 daemon 不开端口，所以命令行在它的状态目录的 `requests/` 中留下请求文件，daemon 取走、处理后把答复写在旁边（workdeck DN005 §11.4）。daemon 在状态文件中声明能力 `capabilities`（`plugin-restart`、`plugin-reload`、`plugin-respawn`），命令行与 tsw 据此判断；旧版本的 daemon 不声明，命令照旧（W3 退回重启 daemon），W2 报告不支持。

**tsw 要改的**：

| 编号 | 改动 |
| --- | --- |
| T1 | `tsw status serve`（workdeck 拉起的就是它）也提供不要令牌的 `/healthz`，字段与常驻服务相同（`service`、`commit`、`home_key`、`started_at`，DN022 §1、CC022），让更新流程核对实例运行的提交 |
| T2 | 找本数据目录的条目不再依赖安装记录：从 `workdeck plugin list --json` 中找 `spawn` 为 `-m tsw status serve … --home <本数据目录>` 的条目（不论 `id`，用户手工接入的也算）。期望值按条目自己的解释器（`spawn.command`）与 `id`、当前产品检出与数据目录生成 manifest，与条目按规范化 JSON 比较。安装记录只用于判断“该不该接入”（保存的答案），`tsw setup` 的摘要在条目替换后同步更新 |
| T3 | `update-plan` 的状态增加 `workdeck`：命令是否可用、是否支持 W2–W4，本数据目录的条目（`id`、是否等于当前 manifest、运行状态、实例 `/healthz` 报告的提交）。`dashboard_restart` 在以下任一情况出现并为 `pending`：常驻服务的提交不是终点（现有）；条目与当前 manifest 不同；workdeck 实例的提交不是终点。DN030 §1 表中 `install` 类别按安装记录判断 workdeck 条目过期的那一项并入这里，不再要求为此重跑安装 |
| T4 | `tsw dashboard restart` 扩为“让本数据目录的所有 Dashboard 用上当前的代码与条目”：① 已安装常驻服务时重启它（现有）；② workdeck 中有本数据目录的条目且与当前 manifest 不同时，把 manifest 写到临时文件后运行 `workdeck plugin add <文件> --replace`（W3：只重启这一个插件）；③ 条目一致而实例的提交不是 `HEAD` 时运行 `workdeck plugin restart <id>`（W2）；④ 等实例的 `/healthz`（地址来自 W4）报告的提交等于 `HEAD`，至多 30 秒。逐项输出结果；没有 workdeck 命令或没有本数据目录的条目时跳过 ②–④ 并说明 |
| T5 | workdeck 不支持 W2–W4 时，`dashboard restart` 不结束进程、不重启 daemon，把 ②–④ 报告为未完成，给出用户步骤：先更新 workdeck（`workdeck update`），再运行一次 `tsw dashboard restart`（或在主会话中说一句由主会话运行）。`update-plan` 把这一项的 `who` 写为 `user`。同样作为用户步骤、不自动做的还有两种：条目的标签端点与当前 manifest 不同（workdeck 替换它要重启整个 daemon，W3），以及 `workdeck plugin list` 失败（状态未知，不当作“没有条目”）。终端更新中同步失败（不是等用户步骤）时 `dashboard_restart` 记为失败 |
| T6 | 已打开的 Dashboard 页面在实例重启后带着旧的页面令牌，按钮请求被拒绝：页面收到令牌失效的拒绝时，提示“Dashboard 已重启，请刷新页面”并给出刷新按钮，不显示成一般的失败 |
| T7 | 兜底（2026-12-01 实测：终端更新重建投影后，workdeck 拉起的旧进程仍被当作 `ready`，每个请求都报“投影版本与当前 tsw 不一致”）：workdeck 拉起的实例遇到比自己代码新的投影（投影记录的归约版本大于自己的 `REDUCER_VERSION`，说明自己是旧代码、投影已由新运行时重建）时，若环境声明会被重新拉起（W1 的 `WORKDECK_PLUGIN_RESPAWN=1`），就退出，由 workdeck 用当前代码重新拉起；没有这个声明时照旧报错。实例每 5 秒只读地查看一次投影记录的归约版本（不建投影、不写），发现后停止服务、正常退出。这一步不提前换代码：投影已经重建，旧进程什么也读不了 |

**谁触发，哪些步骤要用户确认**：

- **主会话中说“更新 tsw”**：`dashboard_restart` 仍是无影响的动作（只换 Dashboard 进程与本数据目录的插件条目，不碰任何会话，也不重启 workdeck daemon），用户的这句话就是确认（偏好 P-1，DN030 §1“谁触发”）。主会话运行 `tsw dashboard restart`，这本来就是主会话可以运行的命令（CC030 §2）；它内部调用的 workdeck 命令只改本数据目录的条目、只重启这一个插件。
- **终端 `tsw host update`**（DN031）：同一个动作，不再另外确认。
- **要用户做的只有一种情况**：本机的 workdeck 太旧（T5）。用户在终端更新 workdeck（更新 workdeck 本身会重启它的 daemon，这是用户自己的操作），之后再运行一次 `tsw dashboard restart`。只需要一次：此后的 tsw 更新都由上面的流程完成。
- **不经更新流程时**：Dashboard 进程崩溃或被结束，由 W1 自动恢复，不需要任何人；用户想手动重启时运行 `workdeck plugin restart tsw` 或 `tsw dashboard restart`。worker 与例行会话照旧不能运行 `tsw dashboard restart`（以 `host_session_cli` 拒绝）。

**不是 `tsw setup` 安装的机器**：T2、T3 只看 workdeck 报告的条目，不看安装记录。用户手工 `workdeck plugin add http://127.0.0.1:<端口>/` 接入的条目来自常驻服务的 `/.well-known/workdeck-plugin.json`，它的 `spawn` 同样带 `--home <本数据目录>`，可以识别；本机从没接入 workdeck（没有这样的条目）时什么都不做，也不提示接入（是否接入仍是 `tsw setup` 的问题，DN009 §5）。

**验证**：生效后再运行 `update-plan`，`dashboard_restart` 不再 `pending`：条目等于当前 manifest、实例报告的提交等于终点。本任务合并后实测一次：更新 tsw 之后经 workdeck 打开的 Dashboard 是新版本，条目含当前 manifest 的字段。

**落地顺序**：workdeck 的改动先合并并由用户更新本机的 workdeck；tsw 的改动按 T5 兼容旧 workdeck，可以先于或后于它合并。

## 附录 A：备选方案存档

| 事项 | 采用 | 备选与不采用的原因 |
| --- | --- | --- |
| workdeck 拉起的 Dashboard 怎样换上新代码（DN032，T382） | 更新流程的 `dashboard_restart` 经 `workdeck plugin restart` 只重启这一个插件，再核对 `/healthz` 的提交；T7 只在投影已由新版本重建时让旧实例退出 | 实例自己发现提交变化后退出、靠 W1 重新拉起：拉取之后、render 与重建投影之前就换上新代码，绕过更新流程的顺序与 CI 门槛（DN030 §1 原则 2、5），实例也看不到 workdeck 中的条目是否过期；W1 只用于崩溃恢复 |
| 让条目与 manifest 一致、让进程重启的手段（DN032，T382） | workdeck 的命令接口（W2–W4）：`plugin add --replace` 只重启该插件、`plugin restart`、`plugin list --json` | 继续重启整个 workdeck daemon：断开门户中所有会话的连接，要用户同意，并出现过两个 daemon 同时运行。tsw 直接读写 `workdeck.json` 或结束进程：越过 workdeck 的命令接口（workdeck 决定 0030），运行中的 daemon 也不会因此生效；结束进程被 auto 模式拦下，且 W1 之前 workdeck 不会重新拉起 |
