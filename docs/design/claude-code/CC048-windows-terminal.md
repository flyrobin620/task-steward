# CC048 Windows 终端中的交互

DN048 在 Windows 上的做法。`setup.ps1` 由 Windows PowerShell 5.1 运行，可能在 Windows Terminal 中，也可能在旧的控制台窗口（conhost）中；Python 子进程继承同一个控制台。

- **转义序列**：Windows 10 1511 起控制台支持 ANSI 转义序列，但旧控制台默认不处理。交互层启动时用标准库 `ctypes` 对标准输出句柄 `GetConsoleMode` / `SetConsoleMode` 加上 `ENABLE_VIRTUAL_TERMINAL_PROCESSING`（`0x0004`），退出时（含 Ctrl+C 与异常）恢复原来的模式；设置失败（不是控制台、或系统太旧）时按 DN048 §4 回退。Windows Terminal 本来就处理，设置照样成功。
- **按键**：`msvcrt.getwch()` 逐键读取，不回显。方向键等功能键先返回前缀 `\x00` 或 `\xe0`，再返回键码：`H` 上、`P` 下、`K` 左、`M` 右；回车为 `\r`，Esc 为 `\x1b`。Ctrl+C 在控制台的处理输入模式下以 `KeyboardInterrupt` 到达，读到 `\x03` 时同样当作取消。
- **文字输入**：仍用 `input()`，保留控制台的行编辑、历史、粘贴与中文输入法。
- **宽度**：收起已回答的问题时，按 `shutil.get_terminal_size()` 的列数与 `unicodedata.east_asian_width`（中文占两列）逐字符模拟折行（行末只剩一列时宽字符整个移到下一行），算出每行实际占了几行，再上移清除。
- **字形**：符号用 WGL4 字符集中的 `►` `√` `×` `–`（旧控制台的默认字体 Consolas 等都有）；入口用 `-X utf8` 运行 Python，控制台输出走宽字符接口，中文与符号都能显示。
- **入口自己的提问**：`setup.ps1` 中“现在用 winget 安装 … 吗”改为方向键选择（“是 / 否”）：用 `[Console]::ReadKey($true)` 读键、`[Console]::SetCursorPosition` 重画两行、`Write-Host -ForegroundColor` 着色（不依赖转义序列，旧控制台也能显示）；`[Console]::IsInputRedirected` 或 `IsOutputRedirected` 为真、宿主不是控制台（`$Host.Name` 不是 `ConsoleHost`）、`TERM=dumb`、控制台窗口窄于 80 列（重画按固定行数上移，窄窗口中会折行）或加了 `-Plain` 时回退到现在的 `Read-Host`，设置了非空的 `NO_COLOR` 时照常选择、不着色（与 DN048 §4 相同）；`-Plain` 同时传给 `--plain`。环境探测的结果行同样着色。会话入口（setup skill）运行的探测脚本 `prereq.ps1` 不提问，不变。
- **测试**：Windows 上的 CI 中标准输入是管道，现有的 `setup.ps1` 表层测试走回退路径；方向键界面由 component 测试注入按键覆盖；真实控制台（Windows Terminal 与 conhost 各一次）由本机实测并截图。
