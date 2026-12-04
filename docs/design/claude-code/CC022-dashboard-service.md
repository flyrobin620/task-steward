# CC022 Dashboard 常驻服务（Windows）

DN022 §1 在 Windows 上的做法。其他操作系统暂不支持安装（`install` 报告不支持，用户照旧在终端运行 `tsw dashboard`）。

- **登记**：`tsw dashboard install`（终端；会话中拒绝）用 `schtasks /Create /XML` 登记任务 `TaskSteward Dashboard (<键>)`，键为数据目录规范路径的 SHA-256 前 8 位（一台机器多个数据目录互不冲突）。任务 XML：登录触发器限当前用户（`<USERDOMAIN>\<USERNAME>`），主体 `InteractiveToken`、`LeastPrivilege`；不限运行时长（`PT0S`）、`IgnoreNew`（不重复启动）、使用电池时也运行、失败后每分钟重试最多 3 次，另有一个从登记时刻（UTC，带 `Z`）起每分钟重复、不限期的时间触发器（服务退出后由它重新启动；不放在登录触发器上，那里的重复要等一次登录才开始，T398，CC033）；动作为 `pythonw.exe -m tsw --home <数据目录> dashboard service`，工作目录为产品仓库（`pythonw.exe` 取当前 Python 同目录的，没有窗口）。实测（T283，2026-11-15）：非提升权限的用户可以用这样的 XML 登记本人的登录触发任务（登记后立即删除）。登记后立即 `schtasks /Run`，等 `/healthz` 应答后输出地址，并提示运行 `tsw dashboard open`。
- **服务**：`tsw dashboard service` 只供计划任务调用（会话中拒绝）：读令牌文件（不存在时退出并写日志），监听 `127.0.0.1:<dashboard.port>`，cookie 加 `Max-Age`（400 天），其余与终端运行的 Dashboard 相同；输出写日志 `%LOCALAPPDATA%\TaskSteward\dashboard\<键>.log`（每次启动覆盖，只记启动、端口与错误）。
- **令牌**：只存摘要。`install` 在 `%LOCALAPPDATA%\TaskSteward\tsw-dashboard-secret\<键>.json`（数据目录之外；用户配置目录的默认权限只允许用户本人与系统）建立登录记录（重装时沿用，已登录的浏览器不失效）；每次 `tsw dashboard open`（终端；会话中拒绝）生成一个新令牌，只把它的 SHA-256 加进记录（保留最近 8 个），用浏览器打开 `http://127.0.0.1:<端口>/?token=…`，令牌不写进任何文件或输出。服务每次核对时读记录，摘要在其中即可登录；cookie 保存的就是这个浏览器自己的令牌，页面按钮用它。之后地址去掉令牌，PWA 从 `http://127.0.0.1:<端口>/` 安装。会话读不到能登录的东西：命令行在会话中拒绝 `install` / `open` / `uninstall` / `service`；记录中只有摘要（Claude Code 的 PreToolUse hook 只挂在编辑类工具与 Bash 等上，Read、Grep、Glob 不经过 hook，所以不能只靠 hook 挡住读取，评审 T283 r1 F1）；CC008 CC-B12 另外拒绝会话的编辑类工具与命令触及这个目录，防止会话改写记录。
- **重启**：`tsw dashboard restart`：`schtasks /End` 后 `/Run`，等 `/healthz` 报告的提交等于产品仓库 `HEAD`（最多 30 秒）。主会话与终端可以运行（与 `host render` 相同的判断，CC030 §2），其他会话拒绝。没有安装时报告“未安装”，不报错。
- **状态**：`tsw dashboard status`（只读，任何会话）：是否登记（`schtasks /Query`）、`/healthz` 是否应答、端口、服务载入的提交是否等于 `HEAD`、日志路径。`install`、`status`、`restart` 都核对应答中的 `home_key`：端口上是另一个数据目录的服务时报告冲突（`conflict`），不算在运行。`/healthz` 不需要令牌，照常核对 `Host`，只返回 `{"service": "tsw-dashboard", "commit", "home_key", "started_at"}`。
- **卸载**：`tsw dashboard uninstall`（终端）：`/End`、`/Delete /F`，删除令牌文件。
- **测试**：任务 XML、命令行参数与令牌文件的读写有 unit / component 测试；`schtasks` 是本仓库之外的平台，测试中替换为记录参数的替身（模拟证据）；真实登记由用户在终端运行 `install` 验证（live，见报告）。
