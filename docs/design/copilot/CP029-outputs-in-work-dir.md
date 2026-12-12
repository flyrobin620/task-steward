# CP029 Copilot app 中给用户看的文件链接

- 状态：已确认（T452，M-T452-5；前版 T439 平铺前缀与 T424 方案及备选均已移至附录 A）
- 实现：[DN029 执行目录中的产出](../DN029-outputs-in-work-dir.md) 第 8 项（会话消息中的文件链接）· 宿主无关核心扩展：[DN049 §10](../DN049-host-neutral-core.md#10-会话文件目录与内置-pr-工具拦截t439)
- 相关：[CP001 §5](CP001-sessions-and-hooks.md#5-版本基线与待验证项的实测t406) 的 V4 · [CP006 §6](CP006-plugins.md#6-第-3-步的实现记录t406) 第 9 条 · [CP008 §3](CP008-guardrails.md#3-解析copilot-的工具与-hook-输入) · workdeck DN005 §11.5、workdeck DN015 §17

本文写 GitHub Copilot app 上的主会话与 worker 怎样给用户看报告、设计文档与图片，使同一条消息在本机 Copilot app 与 workdeck 门户（含手机/经网关）中均能直接左键点开查看，且主会话同时展示多个任务报告时同名相对图片与样式互不覆盖；不再依赖 Dashboard 的 `http://127.0.0.1:...` 链接（避免在 App 内置浏览器中报“需要令牌”），不改动 Claude Code 宿主与 `workdeck`。Claude app 上的做法不变（DN029 第 8 项：每个文件一个相对会话目录的链接）。

## 1. 各种链接在两处的效果

| 链接 | Copilot app（本机） | workdeck 门户（本机与经网关） |
| --- | --- | --- |
| 指向本会话 `files/` 副本的相对链接（含子目录，如 worker 的 `[result.md](result.md)` 或主会话的 `[T001-a1/result.md](T001-a1/result.md)`） | App 按当前会话自己的 files 文件夹（`<COPILOT_HOME>/session-state/<会话 ID>/files/`，默认 `~/.copilot/session-state/<会话 ID>/files/`）即时解析，**左键点击直接在右侧面板打开，且子目录内的同名相对图片按各自子目录独立解析、互不覆盖**（T424 实测平铺直开；T452 由用户在 App 1.7.0 实测 `T901-a1/result.md` 与 `T902-a1/result.md` 均直开且红/蓝 `img/chart.png` 正常显示，记于账本 `M-T452-1`，App `<canvas-context>` 亦确认打开路径为 `files/T902-a1/result.md`；无需 Dashboard 服务、无令牌问题） | 相对路径按会话工作目录解析；不落在 Dashboard 声明的 `work/`、`runs/` 中，不改写 |
| 指向主会话工作区 `runs/` 或 `work/` 的相对链接（如 `[runs/T001/a1/result.md](runs/T001/a1/result.md)`） | **不可靠**：T452 在 Copilot app 1.7.0 文件夹工作区实测并附截图（`M-T452-2`、`M-T452-4`），会话启动后磁盘上新创建的文件会被 App 降级为无链接纯文本（如 `runs/T903/a1/result.md`、`runs/T904/a1/result.md`），或左键打开空白面板（如 `runs/T901/a1/result.md`）；长寿命主会话的新任务报告均在会话启动后新写入，故不采用（详见附录 A） | 按主会话工作目录解析后落在 `runs/`、`work/` 中：T452 在本地只读 workdeck + Edge 中实测 `runs/T901/a1/result.md` 与 `runs/T902/a1/result.md` 自动改写为 `/plugins/tsw/runs/...` 并各自独立渲染红/蓝图片；`work/T901/a1/doc.md` 自动改写为 `/plugins/tsw/work/T901/a1/doc.md`（因探针 `T901` 未在账本投影中登记 attempt，Dashboard 按 DN029 第 2 项返回 404，本次未实测其图片渲染） |
| 指向数据目录 `work/` 或 `runs/` 的本机绝对路径（如 `D:/tsw-home/work/T001/a1/result.md`） | 打不开（CP001 §5 的 V4） | 路径落在 Dashboard `workdeck-manifest` 声明的 `work/`、`runs/` 中时，`workdeck` 自动改写为 `/plugins/tsw/work/...` 或 `/plugins/tsw/runs/...` 并由 Dashboard 只读提供，**本机与经网关均可直接打开，无需 Dashboard 令牌**（workdeck DN005 §11.5） |

因为两种客户端各自稳定支持的路径不同，每个给用户看的文件在消息中写一行、两个均可直接左键打开的链接（§2）。

## 2. 确定性同步与双链接写法

主会话与 worker 要用户看报告、设计稿、图片等文件时，调用 tsw 的确定性 MCP 工具 `stage_file`（只对声明 `session_files` 能力的宿主列出，Claude Code 的 `tools/list` 不包含它，DN049 §10），再把工具返回的双链接原样写进消息：

```markdown
# worker 会话
[result.md](result.md)（[workdeck](D:/tsw-home/work/T001/a1/result.md)）

# 主会话（按任务与目录子空间隔离，避免多任务同名相对资源覆盖）
[T001-a1/result.md](T001-a1/result.md)（[workdeck](D:/tsw-home/runs/T001/a1/result.md)）
```

1. **第一个链接（Copilot app 直开）**：指向本会话 `<COPILOT_HOME>/session-state/<会话 ID>/files/` 中副本的相对链接。
   - **worker 会话**：每个 worker 独占本会话 `files/`，直接落到 `files/<文件名>`（如 `[result.md](result.md)`）及其同级相对资源目录 `files/<相对资源>`。
   - **主会话**（`orchestrator`）：按来源目录自动落入**隔离命名空间子目录**，文档与其引用的相对图片/样式一并复制到该子目录下（无需改写 Markdown/HTML 正文即可隔离同名相对资源，F-T439-1）：
     - `runs/<任务>/<attempt>/<文件名>` → `files/<任务>-<attempt>/<文件名>`（如 `[T001-a1/result.md](T001-a1/result.md)`，其 `img/chart.png` 落入 `files/T001-a1/img/chart.png`；若在 attempt 下更深子目录如 `runs/<T>/<A>/sub/doc.md`，则落入 `files/<T>-<A>/sub/doc.md`）；
     - `work/<任务>/<attempt>/<文件名>` → `files/work-<任务>-<attempt>/<文件名>`（如 `[work-T001-a1/doc.md](work-T001-a1/doc.md)`，避免与同任务 `runs/` 已提交报告的副本互相覆盖；更深子目录同理保留在命名空间下）；
     - `legacy/<子路径>/<文件名>` → `files/legacy/<子路径>/<文件名>`；
     - `runs/` 或 `work/` 下不足三段的顶层文件 → `files/runs/<文件名>` 或 `files/work/<文件名>`。
     - 即使主会话显式传入单段 `name` 参数，目标文件仍落在上述命名空间子目录内（如 `T001-a1/<name>`），避免绕过资源隔离。
   - 路径中的空格等字符按段做 URL 编码（保留 `/`）。在本机 Copilot app 中直接左键点击即可在右侧面板打开，并正确渲染同子目录内的相对图片。
2. **第二个链接（workdeck 门户直开）**：指向数据目录 `work/<任务>/<attempt>/<文件>`（worker 与草稿）或 `runs/<任务>/<attempt>/<文件>`（主会话查看已提交报告）的本机绝对路径，用 `/` 分隔、空格写成 `%20`。workdeck 门户按 `manifest.files` 自动改写到 `/plugins/tsw/...` 并直接展示（含 Markdown 渲染与图片）。不写 `file://`，不放在反引号中，不再贴 `http://127.0.0.1:<端口>/...` 链接。
3. **确定性同步动作**（`stage_file`）：
   - **来源校验**：拒绝 Dashboard 令牌目录（CC-B12）、`.git` 目录、以 `.` 开头的隐藏段、非常规文件与超大文件（上限 10 MiB）。worker 只能同步解析后位于本任务 `writable_roots`（执行目录或已登记的仓库 worktree）内的文件；主会话只能同步解析后位于数据目录 `work/`、`runs/` 或 `legacy/` 内的文件。
   - **worktree 文件自动镜像到执行目录顶层**：worker 传入仓库 worktree 中（或执行目录子目录中）的文件时，App 的 worktree 在数据目录之外、门户不改写指向它的链接；`stage_file` 自动将该文件（及其引用的相对资源）先镜像到 `work/<任务>/<attempt>/<文件名>` 顶层（Dashboard 按 DN029 第 2 项免登记提供顶层 `.md` / `.html` 及同目录资源），再同步到本会话 `files/`，使两个链接同时立即可开。源文件修改后再次调用 `stage_file` 即原子覆盖更新两处副本。
   - **相对图片与样式资源一并复制**：源文件为 `.md` 或 `.html` 时，自动扫描其中相对路径引用的本地图片与样式资源（Markdown `![...](...)`、HTML `<img src="...">` 与样式 `href="..."`，扩展名限定为 DN029 第 2 项允许的资源后缀 `.css`、`.png`、`.jpg`、`.jpeg`、`.gif`、`.webp`、`.svg`、`.ico`、`.bmp`、`.woff`、`.woff2`、`.ttf`、`.otf`），排除外链、`data:`、绝对路径、含 `..` 越界或经符号链接/junction 逃逸出所属根的路径，按原相对路径一并原子复制到目标文档所在目录（worker 为 `files/<rel>`，需要镜像时同步到 `work/<任务>/<attempt>/<rel>`；主会话为 `files/<namespace>/<rel>`）；缺失或被跳过的引用在返回结果的 `skipped_assets` 中列出。
   - **命名空间校验与返回**：主会话命名空间路径段同样逐段校验安全（拒绝空段、`.`、`..`、隐藏段、非法字符、Windows 保留名及符号链接/junction 逃逸）。返回字段保持兼容：`files_path`、`relative_link`、`local_path`、`markdown`（可直接贴入消息的双链接文本）、`copied_assets`、`mirrored_to_work`、`skipped_assets`（主会话另在 `namespace` 字段报告所用子目录，worker 为 `""`）。
4. **安全边界与护栏放行（CP008 §3）**：
   - `session_id` 由宿主的 `preMcpToolCall`（`_meta["tsw/sessionId"]`）或 MCP 进程环境（`COPILOT_AGENT_SESSION_ID`）给出，模型无法伪造；`stage_file` 拒绝含路径分隔符、`..`、`:` 或空字符的 `session_id` 与目标文件名 `name`。
   - 写入前逐级校验 `<COPILOT_HOME>/session-state/<会话 ID>` 与 `files/` 及目标路径不存在指向边界外的符号链接或 junction，并通过 `realpath` 复核目标落在本会话 `files/` 之内。
   - 护栏 `preToolUse`（`Rules._write_problem` 与 `bash_problem`）同时对 Copilot worker 放行**仅限本会话自己的** `files/` **目录**的直接写入（同样逐级校验符号链接与 `realpath` 边界）：严禁写入 `session-state/<本会话 ID>/` 下的其他元文件（如 `events.jsonl`、`plan.md`、`checkpoints/`），严禁跨会话写入 `session-state/<其他会话 ID>/`，严禁借 `..` 或符号链接逃逸。
5. **放置与不使用的工具**：worker 仍把报告草稿与产出写在 `work/<任务>/<attempt>/` 顶层、不写 `runs/`；文档给 `.md`；不使用 App 的 `publish_chat_update` 或 `open_canvas` 发布文件。

## 3. 实现

- **宿主无关核心扩展（DN049 §10）**：
  - `HostCaps` 增加 `session_files: bool = False`，`HostIntegration` 增加 `session_files_dir(session_id, env) -> Path | None`（Claude Code 与假宿主默认返回 `False` / `None`，行为与 golden 快照逐字节不变）。
  - `tsw/host/stage_file.py`：实现 `stage_file` 的来源校验、符号链接/穿越防护、主会话命名空间子目录隔离（`runs/<T>/<A>/` → `<T>-<A>/`、`work/<T>/<A>/` → `work-<T>-<A>/`、`legacy/...` → `legacy/...`）、Markdown/HTML 相对资源解析与复制、worktree 到 `work/<任务>/<attempt>/` 顶层镜像及双链接格式化。
  - `tsw/host/mcp.py`：注册 MCP 工具 `stage_file`（角色 `orchestrator`、`worker`），仅在当前配置宿主声明 `session_files=True` 时于 `tools/list` 列出（确保 Claude 的 `tools-*.json` golden 不变）。
  - `tsw/guard/rules.py`：worker 写入路径检查放行当前宿主 `session_files_dir(who.session_id, self.env)`（经符号链接与真实路径边界校验）。
- **Copilot 宿主实现**（`tsw/hosts/copilot/`）：
  - `tsw/hosts/copilot/__init__.py`：`HostCaps.session_files = True`，实现 `session_files_dir` 返回 `install.copilot_home(env) / "session-state" / session_id / "files"`（校验 `session_id` 为安全单段名）。
  - `tsw/hosts/copilot/slots.md`（`worker-2` 的「问用户」「给用户看的文件链接」与 `orchestrate-16` 汇报待验收提示）与 `tsw/hosts/copilot/integration.py`（`AGENTS_MD`）：改写为调用 `stage_file` 并输出双链接（主会话示例同步更新为 `[T001-a1/result.md](T001-a1/result.md)（[workdeck](D:/tsw-home/runs/T001/a1/result.md)）`，说明按任务子目录隔离文档与相对图片），移除 `http://127.0.0.1:47800/...` 与“右键 Open link”说明。
  - 交叉引用更新：`CP001 §5` V4、`CP006 §6` 第 9 条、`DN029` 第 8 项。
- **测试**：unit 覆盖 `session_files_dir` 校验、主会话命名空间映射与安全校验、相对资源提取、路径穿越/符号链接/跨会话拒绝、槽位与 `AGENTS_MD` 文本；component 覆盖 `stage_file` 完整流程（执行目录文件、worktree 镜像、覆盖更新、主会话多任务同名相对图片 `runs/T001/a1/img/chart.png` 与 `runs/T002/a1/img/chart.png` 及同任务 `work/` vs `runs/` 互不覆盖、自定义 `name` 保持隔离、子目录符号链接逃逸拒绝）、护栏放行本会话 `files/` 并拒绝跨会话与元文件、`tsw host render` 渲染结果与 Claude golden 不变；surface 覆盖 MCP stdio 调用 `stage_file`（含主会话子目录隔离）与 hooks 进程拦截。

## 4. 验证

- unit、component、surface 通过 `python tools/gate.py` 全量门禁。
- live：本机更新后在真实 GitHub Copilot app 与 workdeck 门户中实测：
  1. worker 调用 `stage_file` 同步报告草稿（含相对图片）后发出双链接，本机 Copilot app 左键直开且 workdeck 自动改写；
  2. 主会话依次调用 `stage_file` 同步两个不同任务报告（均引用同名相对图片 `img/chart.png`），确认分别落入 `files/<T1>-a1/` 与 `files/<T2>-a1/` 且同名图片互不覆盖，在 Copilot app 中均能左键直开并各自显示正确图片，同时在 workdeck 门户中点击第二个本机路径链接同样正常打开并渲染各自图片。

## 附录 A：备选方案与历史做法存档

- **主会话直接使用工作区相对链接、免调用同步工具（T452 备选方案）**：因主会话的工作目录即数据目录（所有 `runs/`、`work/` 均在工作区下），曾优先在 GitHub Copilot app 1.7.0 文件夹工作区实测 `[runs/T901/a1/result.md](runs/T901/a1/result.md)` 等工作区相对链接。实测发现：虽然 workdeck 门户能将 `runs/` 改写为 `/plugins/tsw/runs/...` 并隔离渲染红/蓝图片，但本机 Copilot app 1.7.0 对会话运行期间磁盘上新生成的工作区文件存在文件索引缓存/时效缺陷——新建的 `runs/T903/a1/result.md` 与 `runs/T904/a1/result.md`（磁盘文件完整存在、Markdown 链接语法无误）在会话中被直接降级为无链接纯文本（`M-T452-4` 附截图），`runs/T901/a1/result.md` 左键点击打开空白面板（`M-T452-2` 附截图）；而长寿命主会话启动后所有新任务的报告均在之后由 worker 写入。因此不采用工作区相对链接，改用经同机用户实测稳定的 `files/<任务>-<attempt>/` 子目录隔离方案（`M-T452-1`）。
- **主会话平铺前缀加共享资源目录（T439 初版做法）**：文件名为 `<任务>-<attempt>-<文件名>`、资源共享 `files/img/`。文档本身带 `<T>-<A>-` 前缀不冲突，但多个不同任务报告均引用同名相对图片（如 `img/chart.png`）时都会落到主会话共享的 `files/img/chart.png`，后者覆盖前者（F-T439-1）。T452 改为 `files/<任务>-<attempt>/` 子目录隔离后取代本方案。
- **主会话同步时改写 Markdown/HTML 正文中的相对图片路径（T452 备选方案）**：将正文中的 `img/chart.png` 重写为 `T001-a1/img/chart.png`。未采用：T452 中用户于 Copilot app 1.7.0 交互实测确认打开 `T901-a1/result.md` 与 `T902-a1/result.md` 均可直开且红/蓝 `img/chart.png` 正常显示（`M-T452-1`，App `<canvas-context>` 亦记录打开 `files/T902-a1/result.md`；注：该交互测试未另行截屏，最终合并后 live 阶段再作双任务端到端验收），故无需引入脆弱的 Markdown/HTML 正文改写逻辑，且保持报告内容逐字节不变。
- **T424 历史做法：本机绝对路径加 Dashboard 本地地址（右键 Open link）**：此前使用 `http://127.0.0.1:<端口>/...` 并要求右键 Open link。T424 采用并在 App 1.6.2 中验证过，但在 Copilot app 内左键直接点击会在 App 内置浏览器中打开、因缺少 Dashboard 登录 cookie 而报“需要令牌”，必须每次右键选 Open link，且强依赖本机常驻 Dashboard 服务运行（T433 验收时复现此体验问题）。T439 改为同步副本到本会话 `files/` 并在 App 中左键直开，同时保留本机绝对路径供 workdeck 门户经 `manifest.files` 自动改写，故取代本方案。
- **用 Dashboard 只读文件令牌链接 + workdeck HTTP 前缀转译**（F-T424-3、F-T424-4 与 T439 初稿）：在 URL 中带只读文件令牌供 App 内置浏览器免登录访问，并改 workdeck 按插件上游前缀转译 `http://127.0.0.1:...`。未采用（用户 2026-12-11 选择收窄方案）：`workdeck` 已通过 `manifest.files` 自动改写本机绝对路径且无需令牌，而本机 Copilot app 通过本会话 `files/` 副本即可左键直开，不需引入 URL 令牌泄露面，也不需改动 `workdeck` 与 Dashboard 鉴权。
- **用 App 的原生发布工具发布文件**（`publish_chat_update`，F-T421-1 的原提议）：用户不用（2026-12-07）；且 App 只发布会话 checkout 中的文件，执行目录中的报告不能发布，门户中只显示标题（workdeck DN015 §17）。
- **只给 Dashboard 的 http 链接**（T406 的做法）：门户经网关从别的机器看时打不开，且 App 内左键报“需要令牌”。
- **只给本机路径链接**：门户中能打开，Copilot app 中打不开。
- **靠模型调用编辑面板写副本到会话文件目录**（`open_canvas`，T424 备选）：`open_canvas` 不覆盖已有文件，每次修改要换文件名且不自动复制相对图片；T439 改为由确定性 MCP 工具 `stage_file` 原子覆盖同步文件及相对图片。
