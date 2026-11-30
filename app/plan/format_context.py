"""把当前计划快照格式化为可注入 reason 的文本（硬进度）。"""

from __future__ import annotations

from typing import Sequence

from app.plan.models import Plan


def format_plan_context(
    *,
    plan: list[str] | None,
    plan_skipped: bool,
    plan_step_index: int = 0,
    plan_status: Sequence[str] | None = None,
) -> str:
    """
    生成注入 reason 的硬进度计划块；无计划或已跳过时返回空串。

    内部组装 Plan 后调用 ``format_for_prompt``（``[done]`` / ``→`` / ``[ ]``）。
    """
    return Plan.from_state(
        {
            "plan": list(plan or []),
            "plan_skipped": plan_skipped,
            "plan_step_index": plan_step_index,
            "plan_status": list(plan_status) if plan_status is not None else None,
        }
    ).format_for_prompt()
