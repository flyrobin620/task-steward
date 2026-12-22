# DN051 按模型系列确定性注入信任边界与反过度防御指引

- 状态：已确认（T524 r1 共创定案 `M-T524-1` / `M-T524-2` / `M-T524-3`，r2 同步实现）
- 日期：2026-12-22
- 相关：[DN001 总体架构](DN001-architecture.md) · [DN003 统一配置](DN003-unified-config.md) · [DN004 worker 自评审](DN004-worker-self-review.md) · [DN007 账本与上下文检索](DN007-ledger-and-context.md) · [DN008 校验原则](DN008-guardrails.md)

## 1. 背景与目标

`T514`–`T523` 表明，即便业务仓库已有本机可信决定（如 `workdeck` 决定 0008 / DN002 §4），GPT（Astra）模型系列在 `design` 与 `code` 任务中仍容易在同边界同权限主体之间堆砌防篡改校验，且设计一旦入库，下游实现与评审容易被验收条款锁定。

本设计按以下原则建立极简、确定性的模型系列条件注入机制（不新增 `preToolUse` 护栏，不向各业务仓库重复复制手册）：

1. **按模型系列与任务类型条件触发**：仅针对命中的模型系列（如 `gpt-`）且仅在 `design` / `code` 任务生效，不污染 `research` 或非目标模型任务。
2. **正面划定信任边界**：先显式写出 Trust Boundary 与边界内可信范围（Trusted Zone），遵守“安全防御只建在边界上，不建在边界内”，区分真实跨边界/防错/测试隔离与纯同边界防篡改。
3. **三向对称闭环**：GPT 作作者（任务书注入规则 A）、非 GPT 评审/监修 GPT 产出（注入规则 B）、GPT 担任评审者（注入规则 C），覆盖原生自评审、Neon 监修与直接交叉互评。
4. **单一事实源与兼容升级**：通过任务级 `worker` 覆盖与 attempt 启动模型冻结消除模型识别漂移；`model_guidance` 在内置默认中保持关闭，确保旧配置升级行为零变化。

## 2. 任务级 `worker` 覆盖与 attempt 启动模型冻结

在 `task_register` 与 `task_update`（以及 `tsw task register --worker`）新增可选对象 `worker`（与 `reviewer` 对称）：

- `model`（可选，匹配 `MODEL_ID`）、`effort`（可选，取 `EFFORTS` 之一）：**真实启动覆盖**。新建 attempt 时，由 `tsw.guidance.resolve_worker(config, task_row)` 统一解析有效启动配置，在 `attempt.start_requested` 中记录 `worker` / `worker_model` / `worker_effort` 并投影至 `attempts.worker_model` / `attempts.worker_effort`；同时在 `attempt_start` 返回值中统一提供 `worker: {"model", "effort"}`（支持 `launch_options` 的宿主如 Copilot 同步镜像至 `launch_options`，无 `launch_options` 的宿主如 Claude Code 由 `tsw-orchestrate` skill 传给 `start_session`；不支持单会话模型覆盖的宿主需在其文档明示限制）。
- `author_model`（可选，匹配 `MODEL_ID`）：**声明式代码/设计作者模型标记**，覆盖「Neon worker 监修本机 Codex CLI（`gpt-*`）」等由外部编码模型实际产出内容的场景，由主会话受理/更新时如实维护，不增设运行时进程探测。

解析优先级（消除启动后全局 `roles.worker.model` 变更引起的判定漂移）：

- **运行中/既有 attempt**：`effective_worker_model` 优先取该 attempt 冻结的 `attempts.worker_model`，再回退 `task.worker.model` 与全局 `roles.worker.model`；`effective_author_model` 优先取显式 `task.worker.author_model`，否则取 `effective_worker_model`。
- **新 attempt 与备用会话池（DN038）**：新创建会话按最新配置解析并冻结；通过 `_claim_spare` 认领备用会话时，以该备用会话在 `spares.model` / `spares.effort` 记录的实际启动值为准冻结 `attempts.worker_model` / `worker_effort`。若任务显式指定了 `task.worker.model` 且与备用会话的 `model` 不一致，则拒绝认领（`auto` 跳过不匹配的备用会话，指定 ID 报 `spare_model_mismatch`），沿用既有等待新建会话流程。
- **`task_update` 与状态机流转**：省略 `worker` 保留原值，传 `{}` 清除覆盖并回退全局默认，更新后立即重渲染 `brief.md` 并通知会话重读。仅改 `author_model` 时既有会话重读即可；改变启动模型 `worker.model` 且已有旧模型会话时，宿主会话不能原地换模型——`standby` 在派发前按 `attempt_update(event="replaced")` 替换，`in_progress` 满足 T14 条件时先核实 worker 停止再执行 `task_pause` → `attempt_update(event="replaced")` → `task_resume` 重新派发，`dispatching` 先按既有派发/对账收口，`waiting_user` 先按输入流程恢复后再切换。

## 3. 三向条件注入与内置规则

`tsw/guidance.py` 内置三段精简规则（共享同一前提：必须守住跨网络/跨用户/跨权限与低完整性隔离、凭据零泄露、诚实操作防错/防写坏数据、测试隔离及用户已批准例外；仅对唯一目的为抵抗同边界同权限主体的防篡改措施标 `high` 阻断并要求删除，混合用途先保跨界目标再简化实现，真机/CI 误杀作为重审边界的触发器）：

| 标识 | 触发位置 | 触发条件（当 `model_guidance.enabled` 为真且 `task.kind` 命中 `kinds`） |
| --- | --- | --- |
| `builtin:gpt-trust-boundary`（规则 A） | `brief.md` | `effective_author_model` 命中 `match_prefixes` |
| `builtin:review-gpt-overdefense`（规则 B） | `brief.md`（监修）与 `review/rK-request.md` | 监修：`effective_author_model` 命中且 `effective_worker_model` 未命中；原生评审：`effective_author_model` 命中且 `reviewer_model` 未命中 |
| `builtin:gpt-reviewer-boundary`（规则 C） | `review/rK-request.md` | `reviewer_model` 命中 `match_prefixes` |

单 `code` 任务同时包含设计与实现两阶段时，在流程上设两个人工检查点（无新增工具拦截）：设计/文档 diff 送用户确认（DN016 §2）前先经 Neon 按规则 B 审核，编码完成后二次审核。用户授权双 worker 直接交叉互评（临时关闭原生 `self_review`、无 `rK-request.md`）时，主会话运行只读命令 `tsw review guidance <任务 ID> --reviewer-model <评审者模型> --json` 获取按 `model_guidance.enabled`、系列 `kinds`、冻结作者模型与评审者模型解析的规则文本（关闭或任务类型未列入该系列 `kinds`——内置 `gpt` 预设仅覆盖 `design` / `code`，排除 `research`——时返回空），非空时原样附在互评交接消息中。

## 4. 配置契约、兼容性与降级回退

统一配置新增可选段 `model_guidance`（DN003）：

```json
{
  "model_guidance": {
    "enabled": false,
    "series": {}
  }
}
```

已有环境经一次 `config_change` 即可启用内置 `gpt` 预设（非权限类键，不需改写业务仓库）：

```json
{
  "op": "set",
  "path": "model_guidance",
  "value": {
    "enabled": true,
    "series": {
      "gpt": {
        "match_prefixes": ["gpt-"],
        "kinds": ["design", "code"],
        "author_brief": "builtin:gpt-trust-boundary",
        "review_of_author": "builtin:review-gpt-overdefense",
        "as_reviewer": "builtin:gpt-reviewer-boundary"
      }
    }
  }
}
```

- **向后兼容与校验**：内置默认 `enabled: false`、`series: {}`，既有配置升级后任务书与评审请求保持原有行为不变。新安装（`tsw setup`）写入启用 `gpt` 预设的配置。`series` 中每个已配置系列必须给出非空 `match_prefixes` 与非空 `kinds`；`author_brief`、`review_of_author`、`as_reviewer` 支持 `builtin:<id>` 或数据目录内相对路径文件覆盖，启动校验拒绝未知内置标识、空前缀、缺失 `kinds` 或不存在的文件。
- **投影版本与升级**：`tasks` 表新增 `worker TEXT NOT NULL DEFAULT '{}'`、`attempts` 表新增 `worker_model TEXT` / `worker_effort TEXT`、`spares` 表新增 `model TEXT` / `effort TEXT`，`REDUCER_VERSION` 从 `11` 升至 `12`（DN007 §3.4）。旧事件缺省字段时无损归约。
- **降级与回退步骤**：回退到不支持本特性的旧版本前，依次执行：① 结束使用任务级 `worker` 覆盖的活动任务（或经 `task_update(worker={})` 清除覆盖）并排空在途评审；② 从 `config/task-steward.json` 移除 `model_guidance` 段（避免旧版校验因未知字段报错）；③ 切回目标旧版本（`REDUCER_VERSION = 11`）后显式运行 `tsw ledger rebuild` 重建投影；④ 重新执行 `tsw host render` 并按宿主流程重启。
