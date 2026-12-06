"""
Plan 领域包：解析步骤、注入格式化、硬进度推进、replan。

是否 need_plan 的实现在平级包 ``app.classify``；本包再导出 ``need_plan`` 以兼容旧导入。
评价逻辑见 ``app.evaluation``。
"""

from app.plan.format_context import format_plan_context
from app.plan.messages import effective_user_task, first_user_text
from app.plan.models import Plan, StepStatus, clamp_step_index, iter_tool_results
from app.classify import need_plan
from app.plan.parse import parse_plan_output
from app.plan.progress import (
    advance_after_tools,
    advance_one_success,
    advance_plan_from_state,
    mark_current_failed,
    tool_result_is_success,
)
from app.plan.replan import (
    build_replan_human_message,
    describe_failed_step,
    recent_tool_failures,
    should_enter_replan,
)

__all__ = [
    "Plan",
    "StepStatus",
    "clamp_step_index",
    "iter_tool_results",
    "need_plan",
    "parse_plan_output",
    "format_plan_context",
    "first_user_text",
    "effective_user_task",
    "tool_result_is_success",
    "advance_after_tools",
    "advance_one_success",
    "advance_plan_from_state",
    "mark_current_failed",
    "build_replan_human_message",
    "describe_failed_step",
    "recent_tool_failures",
    "should_enter_replan",
]
