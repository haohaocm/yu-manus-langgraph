"""
硬进度推进：根据本轮工具结果更新 Plan（工具成功 ⇒ 当前步完成）。

不做评价节点；不做「工具是否匹配步骤标题」的语义判断。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable

from app.plan.models import Plan, StepStatus, clamp_step_index, iter_tool_results


def tool_result_is_success(name: str, content: str) -> bool:
    """
    判断单次工具结果是否视为成功。

    规则：首行（小写）以 ``error:`` 开头，或首行含 `` error:``（如 semantic_search）→ 失败；
    其余视为成功。``terminate`` 由推进逻辑单独跳过，不在此返回 False 表示业务失败。
    """
    text = (content or "").strip()
    if not text:
        return True
    first = text.splitlines()[0].strip().lower()
    if first.startswith("error:"):
        return False
    if " error:" in first:
        return False
    return True


def mark_current_failed(plan: Plan) -> Plan:
    """将当前焦点步标为 failed，不移动 cursor。"""
    if plan.skipped or not plan.steps:
        return plan
    n = len(plan.steps)
    idx = clamp_step_index(plan.step_index, n)
    if idx >= n:
        return plan
    statuses: list[StepStatus] = list(plan.statuses)
    while len(statuses) < n:
        statuses.append("pending")
    statuses[idx] = "failed"
    return replace(plan, statuses=tuple(statuses), step_index=idx)


def advance_one_success(plan: Plan) -> Plan:
    """一次成功工具：当前步 → done，cursor +1，新当前 → in_progress。"""
    if plan.skipped or not plan.steps:
        return plan
    n = len(plan.steps)
    idx = clamp_step_index(plan.step_index, n)
    if idx >= n:
        # 已全部完成，不再前进
        return replace(
            plan,
            step_index=n,
            statuses=tuple("done" for _ in plan.steps),
        )
    statuses: list[StepStatus] = list(plan.statuses)
    while len(statuses) < n:
        statuses.append("pending")
    statuses[idx] = "done"
    new_idx = idx + 1
    if new_idx < n:
        statuses[new_idx] = "in_progress"
    else:
        # 全部完成
        statuses = ["done"] * n
        new_idx = n
    return replace(plan, statuses=tuple(statuses), step_index=new_idx)


def advance_after_tools(
    plan: Plan,
    tool_results: Iterable[Any],
) -> Plan:
    """
    根据本轮工具结果推进计划；返回新 Plan（不修改入参）。

    - ``terminate``：不计入步推进
    - 工具失败：当前步标 failed，**整轮停止推进**（本轮后续成功也不再 +1）
    - 工具成功：每成功一次非 terminate 工具，进度 +1
    - 已 skip / 空清单：原样返回
    """
    if plan.skipped or not plan.steps:
        return plan

    current = plan
    for name, content in iter_tool_results(tool_results):
        if (name or "").strip() == "terminate":
            continue
        if not tool_result_is_success(name, content):
            return mark_current_failed(current)
        current = advance_one_success(current)
    return current


def advance_plan_from_state(
    state: dict[str, Any] | None,
    tool_results: Iterable[Any],
) -> dict[str, Any]:
    """
    从 state 组装 Plan、按工具结果推进，返回可合并进节点更新的字段补丁。

    若计划已 skip，返回空 dict（不改写 state）。
    """
    plan = Plan.from_state(state)
    if plan.skipped:
        return {}
    updated = advance_after_tools(plan, tool_results)
    return updated.to_state_updates()
