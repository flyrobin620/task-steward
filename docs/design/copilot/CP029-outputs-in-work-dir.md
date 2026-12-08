# CP029 Copilot app 中给用户看的文件链接

- 状态：已确认（T424，用户 2026-12-08 选择本文的做法：“A，还要确保workdeck能看。同时CC这边不变”）
- 实现：[DN029 执行目录中的产出](../DN029-outputs-in-work-dir.md) 第 8 项（会话消息中的文件链接）
- 相关：[CP001 §5](CP001-sessions-and-hooks.md#5-版本基线与待验证项的实测t406) 的 V4 · [CP006 §6](CP006-plugins.md#6-第-3-步的实现记录t406) 第 9 条 · workdeck DN005 §11.5、workdeck DN015 §17

用户要求（2026-12-07，T424）：“不用 publish chat update，workdeck 和 copilot app 里面都能看到文件内容就可以了。”本文写 Copilot app 上的主会话与 worker 怎样给用户看报告、设计文档等文件，使同一条消息在 Copilot app 与 workdeck 门户中都能打开文件、看到内容。Claude app 上的做法不变（DN029 第 8 项：每个文件一个相对会话目录的链接）。

## 1. 各种链接在两处的效果

| 链接 | Copilot app | workdeck 门户 |
| --- | --- | --- |
| 本机绝对路径（`C:/…/work/T001/a1/result.md`；`file:///`、反斜杠、裸路径、反引号中的路径同样） | 打不开（CP001 §5 的 V4，T406 实测；T424 在 App 1.6.2 的对话中逐一实测） | 路径在 Dashboard 声明的 `work/`、`runs/` 中时，改写到 Dashboard 的挂载并由它提供，本机与经网关都能打开（workdeck DN005 §11.5；T421 在 Copilot 对话中实测，需要 workdeck daemon 为 `9b89590` 或之后） |
| 相对路径（`../result.md`、`runs/T001/a1/result.md`） | App 按会话自己的 files 文件夹（`~/.copilot/session-state/<会话 ID>/files/`）解析，不按 checkout：只有那里的文件能在右侧面板打开（T424 实测：对话中 `[G](link-test.md)` 打开了该文件夹中的文件；文件夹项目会话中 `./AGENTS.md` 打开空白面板，`work/…`、`runs/…`、`../…` 不显示为链接；仓库会话中 `README.md` 等打不开）。数据目录中的文件都不在那里 | 按会话工作目录解析后再按上一行处理。worker 的工作目录是 App 建的 worktree，在数据目录之外（CP010 §2），解析结果不在 Dashboard 声明的目录中，不改写；主会话的工作目录是数据目录，`runs/…`、`work/…` 可以 |
| Dashboard 的 http 链接（`http://127.0.0.1:<端口>/work/T001/a1/result.md`） | 直接点击在 App 自带的浏览器中打开，那里没有 Dashboard 的登录 cookie，显示“需要令牌”；右键选 Open link 在系统浏览器中打开，用户在那里已登录 Dashboard，能看到内容（T424 实测） | 门户不改写 http 链接，原样指向 `127.0.0.1`：在装 Dashboard 的那台机器上看门户时能打开，经网关从别的机器看时打不开 |

没有一种链接在两处都能打开，所以每个文件给两个链接，写在同一行（§2）。App 的右侧面板（Editor canvas）由模型调用 `open_canvas` 打开，也只接受会话 checkout 或 files 文件夹中的相对路径（`list_canvas_capabilities` 的说明，T424），不用于数据目录中的文件（附录 A）。

## 2. 写法

主会话与 worker 要用户看一个文件时（提问、汇报、交验收），每个文件写一行，两个链接：

```markdown
[result.md](D:/tsw-home/work/T001/a1/result.md)（Copilot app 中右键选 Open link：[Dashboard](http://127.0.0.1:47800/work/T001/a1/result.md)）
```

1. **第一个链接：本机绝对路径**，供 workdeck 门户使用。用 `/` 分隔；路径中的空格等字符写成百分号编码（空格为 `%20`），门户会解码（workdeck DN005 §11.5 第 2 步）。worker 从 `whoami` 的 `writable_roots`（执行目录的绝对路径）拼出，主会话从数据目录拼出。不写 `file://`，不放在反引号中。
2. **第二个链接：Dashboard 的地址**，供 Copilot app 使用，链接前写明“Copilot app 中右键选 Open link”：直接点击会在 App 自带的浏览器中打开，那里没有 Dashboard 的登录 cookie（§1）。`url` 加文件在数据目录中的相对路径（`work/<任务>/<attempt>/<文件>`、`runs/<任务>/<attempt>/<文件>`）。`url` 用只读的 `tsw dashboard status --json --home <数据目录>` 取得（worker 与主会话都可以在会话中运行；Copilot 会话的 shell 中没有 `TSW_HOME`，worker 的工作目录又在数据目录之外，所以明确给出 `--home`）。`running` 为 false 时（没有装常驻服务或服务没在运行）只给第一个链接，并告诉用户在 Copilot app 中看文件要先在终端启动 Dashboard：`installed` 为 false 时运行 `tsw dashboard install --home <数据目录>`，为 true 时运行 `tsw dashboard restart --home <数据目录>`（`tsw dashboard open` 只登录、不启动服务）。系统浏览器第一次打开 Dashboard 时需要令牌 cookie，没有时页面提示在终端运行 `tsw dashboard open`。
3. **放在哪里**（与 DN029 第 8 项相同）：worker 把给用户看的文档、报告与图片放在执行目录顶层（`work/<任务>/<attempt>/<文件>`；页面引用的图片可放在顶层下不以 `.` 开头的子目录），Dashboard 不用登记就提供顶层的 `.md` 与 `.html` 及其引用的样式、图片与字体。文档给 `.md`（Dashboard 把 `.md` 直接打开为带图的页面，DN029 第 2、4 项）。worker 不写 `runs/`；已提交的报告链接指向执行目录中的草稿。主会话给已提交的报告时用 `runs/<任务>/<attempt>/result.md`。
4. **仓库 worktree 中的文件**（例如还没合并的设计文档）：Copilot app 的 worktree 在数据目录之外，Dashboard 不提供（它只提供数据目录的 `work/` 与 `runs/` 中的文件，DN029 第 2 项），门户也不改写指向它的链接。要用户看时，先把文件复制到执行目录顶层（它引用的图片按原来的相对路径一并复制到顶层下的子目录），给副本的两个链接，并写明副本来自哪个文件、哪个提交；源文件改动后重新复制。顶层的副本不用 `output_link` 登记；仍可以登记仓库中的源文件，让它出现在「产出」中。
5. 可以另外附上这个任务的单任务视图（`<url>tasks/<任务>`），作为在 Dashboard 中找到全部产出的入口；它不代替每个文件的两个链接。
6. 不用 Copilot app 的 `publish_chat_update` 发布文件（用户要求，附录 A）。

## 3. 实现

- worker：槽位 `worker-2`（`tsw/hosts/copilot/slots.md`）的「给用户看的文件链接」按 §2 改写，「问用户」中仓库 worktree 文件一句改为复制到执行目录顶层（§2 第 4 条）。
- 主会话：Copilot 数据目录的 `AGENTS.md`（`tsw/hosts/copilot/integration.py` 的 `AGENTS_MD`）加一条，给用户看文件时按 §2 给两个链接。
- CP006 §6 第 9 条与 CP001 §5 的 V4 行改为指向本文。
- 测试：unit 核对槽位文字；component 核对 `tsw host render` 为 Copilot 生成的 worker 说明与 `AGENTS.md` 含本规则，不再含“只给 Dashboard 的 http 链接”。

## 4. 验证

- unit 与 component 见 §3。
- live：用 `copilot-e2e` 的槽位（CP001 §7）在真实 Copilot app 上运行（场景配置给运行的数据目录设 `dashboard.port` 为 47811，不与用户自己的 Dashboard 冲突）。worker 在报告消息中按 §2 给出报告草稿的两个链接；然后：
  1. 在 Copilot app 中右键第二个链接选 Open link，在系统浏览器中看到报告内容（操作者观察）；
  2. 运行期间为槽位的数据目录在这个端口起 Dashboard（`tsw status serve`，worker 的 `tsw dashboard status` 因此报告 `running`），用本机 workdeck daemon（`--no-gateway`，只读，Dashboard 插件按 `tsw dashboard workdeck-manifest` 声明槽位数据目录的 `work/`、`runs/`），在浏览器中打开门户中的 worker 会话，点第一个链接，看到同一份报告（截图）。
- live 中的已知差异（T424 实测）：会话 shell 中的 `tsw` 是用户已安装的版本，不是运行用的分支构建；两者版本不同、旧版读不懂运行的配置时，`tsw dashboard status` 退回缺省端口、误报端口冲突，会话就只给第一个链接。正常安装中二者是同一份产品，没有这个差异；live 中要看第二个链接时，请会话在构建目录用 `python -X utf8 -m tsw` 运行这条命令。

## 附录 A：备选方案存档

- **用 App 的 publish_chat_update 发布文件**（F-T421-1 的原提议）：用户不用（2026-12-07）。另外，App 只发布会话 checkout 中的文件，worker 的 checkout 是 App 建的 worktree，执行目录中的报告不能发布；对话（chat）只能发布会话文件，门户中只显示标题（workdeck DN015 §17，T421 实测）。
- **只给 Dashboard 的 http 链接**（T406 的做法）：Copilot app 中能打开，门户经网关从别的机器看时打不开。
- **只给本机路径链接**：门户中能打开，Copilot app 中打不开。
- **在 App 右侧面板中显示副本**：用 `open_canvas`（`scope: workspace`，`content` 为报告内容）把副本写进会话 files 文件夹并打开，再给相对链接，App 中不用 Dashboard。没有选（用户 2026-12-08 选 Dashboard 链接）：副本与原文件会不一致，`open_canvas` 不覆盖已有文件，每次修改要换文件名；图片要另外复制或改成 data URI；files 文件夹不在 worker 的可写路径中；门户中仍要本机路径链接。
- **让门户把指向插件上游地址的链接改写到插件挂载**（`http://127.0.0.1:<端口>/…`）：这样一个 http 链接在两处都能打开，但要改 workdeck 的会话消息改写规则（workdeck DN005 §11.5 只改写本机路径），不在本任务的仓库中。
