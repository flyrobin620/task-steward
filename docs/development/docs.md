# 文档

修改设计文档、图、README 或其他公开文档之前，读本文。

## 语言与格式

| 文档 | 语言 | 格式 |
| --- | --- | --- |
| `README` | 中文 | Markdown + HTML |
| 设计文档 `docs/design/DN*.md` | 中文 | Markdown + HTML |
| 开发规则 `AGENTS.md`、`docs/development/*` | 中文 | 只有 Markdown |
| 决定记录 `docs/decisions/*` | 中文 | 只有 Markdown |
| 代码、标识符、命令、commit message、PR 标题 | 英文 | — |

## Markdown 与 HTML

- Markdown 是来源，HTML 由 `tools/docs.py render` 生成，绝不手工编辑。HTML 自包含，可离线打开并打印，
  内嵌图使用同目录的 SVG。
- 生成的 HTML 记录来源 Markdown 的 SHA-256；`tools/docs.py check` 在两者不一致时失败（报告“已过期”），
  并检查相对链接与锚点有效。来源与视图双向一致：仓库根目录与 `docs/` 下没有来源的 HTML
  （例如文档删除或改名后留下的旧视图）同样使检查失败。
- 改 Markdown 的同一个 PR 里重新生成 HTML。
- HTML 中指向其他文档的链接：对方有 HTML 版（README、设计文档）时指向 `.html`，只有 Markdown 的文档
  （`AGENTS.md`、开发规则、决定记录）保留 `.md` 链接。检查工具核对每个链接的目标存在。

## 设计文档

- 设计分两层：`docs/design/DN<nnn>-*.md` 只写与宿主无关的原则与设计；针对某个宿主（base）的实现放在
  `docs/design/<宿主>/` 下，文件名以宿主前缀加所实现的 DN 编号开头：Claude Code 为 `claude-code/CC<nnn>-*.md`，
  Codex 为 `codex/CX<nnn>-*.md`，GitHub Copilot 为 `copilot/CP<nnn>-*.md`。一个 DN 没有某个宿主的实现时不建对应文件。DN 中只保留指向实现文档的链接，
  不重复宿主细节。
- 一份 DN 只写一个 feature。新 feature 新建 DN，编号顺延；不往已有的 DN 里追加别的 feature。宿主实现
  与它实现的 DN 同号。
- 文件名为 `<编号>-<英文短名>.md`，一级标题为 `# <编号> <中文标题>`。各节从 §1 连续编号，附录从
  “附录 A”起编字母；备选方案放在附录，正文只写确定的方案。
- 引用写成 `DN<nnn> §<n>`、`CC<nnn> §<n>.<m>` 或 `DN<nnn> 附录 <X>`。`tools/docs.py check` 核对全仓库
  （代码注释、测试、目录与规则文档在内）这类引用指向存在的文档与标题；其他仓库的文档写明仓库名
  （`workdeck DN<nnn> §<n>`），不在检查范围内。移动或重新编号章节时，同一 PR 改写所有引用。
- 2026-12 按 feature 拆分前的旧编号与新位置的对照见 [section-map.md](../design/section-map.md)，供查阅
  账本历史与旧报告。
- 实现必须与设计一致。实现中发现设计需要调整时，先改设计文档（同一 PR 或先行的设计 PR），设计改动
  合并前须用户确认。
- 设计文档的“待定”“假设”内容在被决定或验证后更新原处，并在 `docs/decisions/` 记录已确认的决定。
- 状态机等图的权威来源是 `docs/design/diagrams/*.mmd`；SVG 由 `draw.py` 生成，`check.py` 校验每条
  迁移、节点、编号都在图中可见，结果写入 `validation.json`。改 `.mmd` 后同步调整 `draw.py` 的布局，
  再运行两个脚本。

## 公开仓库卫生

- 不提交工作身份、雇主或其他组织的内部信息、内部主机名、本机绝对路径、个人账号以外的身份信息。
- `tools/docs.py check` 包含隐私扫描：内置规则检查本机路径、邮箱等通用模式；额外的私有词表放在
  `.local/privacy-terms.txt`（不提交），存在时一并检查。
- 录制的平台样本与测试夹具同样适用这些规则（[test-environments.md](test-environments.md)）。
