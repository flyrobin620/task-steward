"""The main session's scheduling rules in the skills (T389 R1, R5, R9, R11; T391)."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST = REPO_ROOT / "tsw" / "host"


def _section(text: str, heading: str) -> str:
    """The body of a ``## `` section, up to the next one."""
    start = text.index(heading)
    end = text.find("\n## ", start + len(heading))
    return text[start:] if end < 0 else text[start:end]


@pytest.mark.use_case("UC-PLAN-002")
def test_planning_decides_parallel_runs_by_what_the_tasks_change() -> None:
    skill = (HOST / "orchestrate_skill.md").read_text(encoding="utf-8")
    planning = _section(skill, "## 受理与规划")
    assert "### 能否并行：按任务内容判断" in planning
    # Tasks that change the same place run one after the other: a dependency or a shared resource.
    assert "`task_plan` 的 `dependencies`" in planning
    assert "`task_plan` 的 `resources`" in planning and "`<仓库>:<热点>`" in planning
    assert "`g_res`" in planning
    assert "只能在任务待受理（`intake`）时调用" in planning
    assert "暂不派发这个任务" in planning
    # The hotspot table is there as a reference.
    assert "| 热点类型 | 例子 | 撞过的情形 |" in planning
    kinds = (
        "共享护栏与契约",
        "宿主分支点",
        "测试替身",
        "同一组 Dashboard 文件",
        "按顺序分配的编号",
    )
    for kind in kinds:
        assert f"| {kind} |" in planning
    # A per-repository cap on code tasks: a real rule, default 2, checked by tsw (T392).
    assert "### 每个仓库同时执行的 code 任务的上限" in planning
    assert "每个仓库可以有自己的上限，默认 2，可以改" in planning
    assert "`repositories.<仓库>.scheduling.max_code_tasks`" in planning
    assert "计数与校验由 tsw 做（DN040、G-CAP），你不自己数" in planning
    assert "`dispatching`、`in_progress` 或 `waiting_user`" in planning
    assert "主仓库与每个附加仓库各占一个名额" in planning
    assert "`attention` 的 `code_cap`" in planning and "以 `code_cap` 拒绝" in planning
    assert "没有单次越限的开关" in planning and "`config_change`" in planning
    assert "附加仓库不计" not in planning and "由你在每次派发前计数" not in planning
    dispatch = _section(skill, "## 预启动与派发")
    assert "看 `attention` 的 `code_cap` 中有没有这个任务" in dispatch
    assert "“决定编号的预留”" in dispatch


@pytest.mark.use_case("UC-PLAN-002")
def test_dispatch_reserves_decision_numbers_and_the_worker_uses_them() -> None:
    intake = (HOST / "task_intake_skill.md").read_text(encoding="utf-8")
    reserve = _section(intake, "## 决定编号的预留")
    assert "ls-tree --name-only origin/main docs/decisions/" in reserve
    assert "gh pr list" in reserve and "--json number,files" in reserve
    assert "逐个读还没完成的任务" in reserve and "只作辅助" in reserve
    assert "预留决定编号：<仓库> <编号>" in reserve
    goal = _section(intake, "## 目标的写法")
    assert "“能否并行：按任务内容判断”" in goal
    worker = (REPO_ROOT / "plugin" / "roles" / "worker.md").read_text(encoding="utf-8")
    crossing = worker[worker.index("- **跨任务的事**") :].split("\n- **", 1)[0]
    assert "只用任务书预留的编号" in crossing
    assert "不自己取下一个编号" in crossing


@pytest.mark.use_case("UC-HOST-009")
def test_the_update_previews_before_moving_the_checkout_and_waits_for_a_quiet_time() -> None:
    skill = (HOST / "update_skill.md").read_text(encoding="utf-8")
    timing = _section(skill, "## 0. 时机")
    assert r"tools[\\/](gate|live)\.py" in timing  # a worker running a gate or live: wait
    assert "同一天多次合并攒到一次" in timing
    pulling = _section(skill, "## 1. 拉取")
    preview = pulling.index("tsw host update-plan --to <目标提交>")
    merge = pulling.index("git -C <repo> merge --ff-only origin/main")
    assert preview < merge  # the plan for the target comes before the checkout moves
    # The preview judges by the target (DN030 §3.3, T400): terminal.recommended alone decides.
    assert "`terminal.recommended` 为 true 时不快进" in pulling
    assert "或 `actions` 中有 `ledger_rebuild`" not in pulling
    assert "改了投影版本时 `ledger_rebuild` 算作待做" in pulling
    assert "中间不停下等用户" in pulling
    assert "跳到第 2 节读检出中的流程" in pulling
    where = _section(skill, "## 在哪里做")
    assert "计划中有 `ledger_rebuild` 的，不快进检出，暂停这次更新" in where
