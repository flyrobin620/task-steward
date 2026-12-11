# CP029 Copilot app 中给用户看的文件链接

- 状态：已确认（T439，M-T439-1；前版 T424 方案已移至附录 A）
- 实现：[DN029 执行目录中的产出](../DN029-outputs-in-work-dir.md) 第 8 项（会话消息中的文件链接）· 宿主无关核心扩展：[DN049 §10](../DN049-host-neutral-core.md#10-会话文件目录与内置-pr-工具拦截t439)
- 相关：[CP001 §5](CP001-sessions-and-hooks.md#5-版本基线与待验证项的实测t406) 的 V4 · [CP006 §6](CP006-plugins.md#6-第-3-步的实现记录t406) 第 9 条 · [CP008 §3](CP008-guardrails.md#3-解析copilot-的工具与-hook-输入) · workdeck DN005 §11.5、workdeck DN015 §17

本文写 GitHub Copilot app 上的主会话与 worker 怎样给用户看报告、设计文档与图片，使同一条消息在本机 Copilot app 与 workdeck 门户（含手机/经网关）中均能直接左键点开查看，不再依赖 Dashboard 的 `http://127.0.0.1:...` 链接（避免在 App 内置浏览器中报“需要令牌”），不改动 Claude Code 宿主与 `workdeck`。Claude app 上的做法不变（DN029 第 8 项：每个文件一个相对会话目录的链接）。

## 1. 各种链接在两处的效果

| 链接 | Copilot app（本机） | workdeck 门户（本机与经网关） |
| --- | --- | --- |
| 指向本会话 `files/` 副本的相对链接（如 `[result.md](result.md)`） | App 按当前会话自己的 files 文件夹（`<COPILOT_HOME>/session-state/<会话 ID>/files/`，默认 `~/.copilot/session-state/<会话 ID>/files/`）解析，**左键点击直接在右侧面板打开**（T424 实测；无需 Dashboard 服务、无令牌问题） | 相对路径按会话工作目录解析；worker 的 worktree 不在 Dashboard 声明的 `work/`、`runs/` 中，不改写 |
| 指向数据目录 `work/` 或 `runs/` 的本机绝对路径（如 `D:/tsw-home/work/T001/a1/result.md`） | 打不开（CP001 §5 的 V4） | 路径落在 Dashboard `workdeck-manifest` 声明的 `work/`、`runs/` 中时，`workdeck` 自动改写为 `/plugins/tsw/work/...` 或 `/plugins/tsw/runs/...` 并由 Dashboard 只读提供，**本机与经网关均可直接打开，无需 Dashboard 令牌**（workdeck DN005 §11.5） |

因为两种客户端各自只认其中一种路径，每个给用户看的文件在消息中写一行、两个均可直接左键打开的链接（§2）。

## 2. 确定性同步与双链接写法

主会话与 worker 要用户看不在当前 worktree 内的文件，或要用户在两处都打开仓库 worktree 中的文件（如设计稿、报告草稿、图片）时，调用 tsw 的确定性 MCP 工具 **`stage_file`**（只对声明 `session_files` 能力的宿主列出，Claude Code 的 `tools/list` 不包含它，DN049 §10），再把工具返回的双链接原样写进消息：

```markdown
[result.md](result.md)（[workdeck](D:/tsw-home/work/T001/a1/result.md)）
```

1. **第一个链接（Copilot app 直开）**：指向本会话 `<COPILOT_HOME>/session-state/<会话 ID>/files/` 中副本的相对链接（例如 `[result.md](result.md)`，主会话缺省加上 `<任务>-<attempt>-` 前缀避免多任务同名冲突，如 `[T001-a1-result.md](T001-a1-result.md)`）。路径中的空格等字符做 URL 编码。在本机 Copilot app 中直接左键点击即可在右侧面板打开。
2. **第二个链接（workdeck 门户直开）**：指向数据目录 `work/<任务>/<attempt>/<文件>`（worker 与草稿）或 `runs/<任务>/<attempt>/<文件>`（主会话查看已提交报告）的本机绝对路径，用 `/` 分隔、空格写成 `%20`。workdeck 门户按 `manifest.files` 自动改写到 `/plugins/tsw/...` 并直接展示（含 Markdown 渲染与图片）。不写 `file://`，不放在反引号中，不再贴 `http://127.0.0.1:<端口>/...` 链接。
3. **确定性同步动作（`stage_file`）**：
   - **来源校验**：拒绝 Dashboard 令牌目录（CC-B12）、`.git` 目录、以 `.` 开头的隐藏段、非常规文件与超大文件（上限 10 MiB）。worker 只能同步解析后位于本任务 `writable_roots`（执行目录或已登记的仓库 worktree）内的文件；主会话只能同步解析后位于数据目录 `work/`、`runs/` 或 `legacy/` 内的文件。
   - **worktree 文件自动镜像到执行目录顶层**：worker 传入仓库 worktree 中（或执行目录子目录中）的文件时，App 的 worktree 在数据目录之外、门户不改写指向它的链接；`stage_file` 自动将该文件（及其引用的相对资源）先镜像到 `work/<任务>/<attempt>/<文件名>` 顶层（Dashboard 按 DN029 第 2 项免登记提供顶层 `.md` / `.html` 及同目录资源），再同步到本会话 `files/`，使两个链接同时立即可开。源文件修改后再次调用 `stage_file` 即原子覆盖更新两处副本。
   - **相对图片与样式资源一并复制**：源文件为 `.md` 或 `.html` 时，自动扫描其中相对路径引用的本地图片与样式资源（Markdown `![...](...)`、HTML `<img src="...">` 与样式 `href="..."`，扩展名限定为 DN029 第 2 项允许的资源后缀 `.css`、`.png`、`.jpg`、`.jpeg`、`.gif`、`.webp`、`.svg`、`.ico`、`.bmp`、`.woff`、`.woff2`、`.ttf`、`.otf`），排除外链、`data:`、绝对路径、含 `..` 越界或经符号链接/junction 逃逸出所属根的路径，按原相对路径一并原子复制到 `files/`（需要镜像时也同步到 `work/<任务>/<attempt>/`）；缺失或被跳过的引用在返回结果的 `skipped_assets` 中列出。
   - **返回**：`files_path`、`relative_link`、`local_path`、`markdown`（可直接贴入消息的双链接文本）、`copied_assets`、`mirrored_to_work`、`skipped_assets`。
4. **安全边界与护栏放行（CP008 §3）**：
   - `session_id` 由宿主的 `preMcpToolCall`（`_meta["tsw/sessionId"]`）或 MCP 进程环境（`COPILOT_AGENT_SESSION_ID`）给出，模型无法伪造；`stage_file` 拒绝含路径分隔符、`..`、`:` 或空字符的 `session_id` 与目标文件名 `name`。
   - 写入前逐级校验 `<COPILOT_HOME>/session-state/<会话 ID>` 与 `files/` 及目标路径不存在指向边界外的符号链接或 junction，并通过 `realpath` 复核目标落在本会话 `files/` 之内。
   - 护栏 `preToolUse`（`Rules._write_problem` 与 `bash_problem`）同时对 Copilot worker 放行**仅限本会话自己的 `files/` 目录**的直接写入（同样逐级校验符号链接与 `realpath` 边界）：严禁写入 `session-state/<本会话 ID>/` 下的其他元文件（如 `events.jsonl`、`plan.md`、`checkpoints/`），严禁跨会话写入 `session-state/<其他会话 ID>/`，严禁借 `..` 或符号链接逃逸。
5. **放置与不使用的工具**：worker 仍把报告草稿与产出写在 `work/<任务>/<attempt>/` 顶层、不写 `runs/`；文档给 `.md`；不使用 App 的 `publish_chat_update` 或 `open_canvas` 发布文件。

## 3. 实现

- **宿主无关核心扩展（DN049 §10）**：
  - `HostCaps` 增加 `session_files: bool = False`，`HostIntegration` 增加 `session_files_dir(session_id, env) -> Path | None`（Claude Code 与假宿主默认返回 `False` / `None`，行为与 golden 快照逐字节不变）。
  - `tsw/host/stage_file.py`：实现 `stage_file` 的来源校验、符号链接/穿越防护、Markdown/HTML 相对资源解析与复制、worktree 到 `work/<任务>/<attempt>/` 顶层镜像及双链接格式化。
  - `tsw/host/mcp.py`：注册 MCP 工具 `stage_file`（角色 `orchestrator`、`worker`），仅在当前配置宿主声明 `session_files=True` 时于 `tools/list` 列出（确保 Claude 的 `tools-*.json` golden 不变）。
  - `tsw/guard/rules.py`：worker 写入路径检查放行当前宿主 `session_files_dir(who.session_id, self.env)`（经符号链接与真实路径边界校验）。
- **Copilot 宿主实现（`tsw/hosts/copilot/`）**：
  - `tsw/hosts/copilot/__init__.py`：`HostCaps.session_files = True`，实现 `session_files_dir` 返回 `install.copilot_home(env) / "session-state" / session_id / "files"`（校验 `session_id` 为安全单段名）。
  - `tsw/hosts/copilot/slots.md`（`worker-2` 的「问用户」「给用户看的文件链接」）与 `tsw/hosts/copilot/integration.py`（`AGENTS_MD`）：改写为调用 `stage_file` 并输出双链接，移除 `http://127.0.0.1:47800/...` 与“右键 Open link”说明。
  - 交叉引用更新：`CP001 §5` V4、`CP006 §6` 第 9 条、`DN029` 第 8 项。
- **测试**：unit 覆盖 `session_files_dir` 校验、相对资源提取、路径穿越/符号链接/跨会话拒绝、槽位文本；component 覆盖 `stage_file` 完整流程（执行目录文件、worktree 镜像、覆盖更新、主会话 `runs/` 前缀、相对图片复制、逃逸拒绝）、护栏放行本会话 `files/` 并拒绝跨会话与元文件、`tsw host render` 渲染结果与 Claude golden 不变；surface 覆盖 MCP stdio 调用 `stage_file` 与 hooks 进程拦截。

## 4. 验证

- unit、component、surface 通过 `python tools/gate.py` 全量门禁。
- live：本机更新后在真实 GitHub Copilot app 与 workdeck 门户中实测：
  1. worker 调用 `stage_file` 同步报告草稿（含相对图片）后发出双链接；
  2. 在 Copilot app 内直接左键点击第一个相对链接，在右侧面板直接打开报告内容（无“需要令牌”提示）；
  3. 同一消息在 workdeck 门户中点击第二个本机路径链接，自动改写到 `/plugins/tsw/work/...` 并打开渲染后的报告与图片。

## 附录 A：备选方案与历史做法存档

- **T424 历史做法：本机绝对路径 + Dashboard `http://127.0.0.1:<端口>/...`（右键 Open link）**：T424 采用并在 App 1.6.2 中验证过，但在 Copilot app 内左键直接点击会在 App 内置浏览器中打开、因缺少 Dashboard 登录 cookie 而报“需要令牌”，必须每次右键选 Open link，且强依赖本机常驻 Dashboard 服务运行（T433 验收时复现此体验问题）。T439 改为同步副本到本会话 `files/` 并在 App 中左键直开，同时保留本机绝对路径供 workdeck 门户 via `manifest.files` 自动改写，故取代本方案。
- **用 Dashboard 只读文件令牌链接 + workdeck HTTP 前缀转译**（F-T424-3、F-T424-4 与 T439 初稿）：在 URL 中带只读文件令牌供 App 内置浏览器免登录访问，并改 workdeck 按插件上游前缀转译 `http://127.0.0.1:...`。未采用（用户 2026-12-11 选择收窄方案）：`workdeck` 已通过 `manifest.files` 自动改写本机绝对路径且无需令牌，而本机 Copilot app 通过本会话 `files/` 副本即可左键直开，不需引入 URL 令牌泄露面，也不需改动 `workdeck` 与 Dashboard 鉴权。
- **用 App 的 `publish_chat_update` 发布文件**（F-T421-1 的原提议）：用户不用（2026-12-07）；且 App 只发布会话 checkout 中的文件，执行目录中的报告不能发布，门户中只显示标题（workdeck DN015 §17）。
- **只给 Dashboard 的 http 链接**（T406 的做法）：门户经网关从别的机器看时打不开，且 App 内左键报“需要令牌”。
- **只给本机路径链接**：门户中能打开，Copilot app 中打不开。
- **靠模型调用 `open_canvas` 写副本到 `files/`**（T424 备选）：`open_canvas` 不覆盖已有文件，每次修改要换文件名且不自动复制相对图片；T439 改为由确定性 MCP 工具 `stage_file` 原子覆盖同步文件及相对图片。
