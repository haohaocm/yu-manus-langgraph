"""
HITL-DYN D4：连续拒绝计数与升格 replan / 用尽后停止。

工具包装层只能返回 ``error: user rejected...`` 字符串；真正改 state / 路由
在 tools 节点出口调用本模块。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable

from langchain_core.messages import ToolMessage

from app.config import Settings, get_settings
from app.plan.models import Plan
from app.plan.progress import mark_current_failed, tool_result_is_success
from app.plan.replan import should_enter_replan

# 与 gate.wrap_tool_with_hitl 拒绝文案对齐
_USER_REJECT_MARKER = "error: user rejected"


def is_hitl_user_reject(content: str | None) -> bool:
    """判断工具返回是否为人拒绝（非 hard_deny）。"""
    text = (content or "").strip().lower()
    return text.startswith(_USER_REJECT_MARKER) or _USER_REJECT_MARKER in text[:80]


def count_hitl_rejects(tool_messages: Iterable[Any]) -> int:
    """统计本轮 ToolMessage 中的人拒绝条数。"""
    n = 0
    for msg in tool_messages or []:
        content = getattr(msg, "content", None)
        if content is None and isinstance(msg, dict):
            content = msg.get("content")
        if is_hitl_user_reject(str(content) if content is not None else ""):
            n += 1
    return n


def _round_has_non_reject_success(tool_messages: Iterable[Any]) -> bool:
    """
    本轮是否存在「非拒绝且契约成功」的工具结果。

    用于打断「连续拒绝」：人曾批准并执行成功，或模型改走只读成功路径。
    """
    for msg in tool_messages or []:
        name = str(getattr(msg, "name", None) or "")
        content = str(getattr(msg, "content", None) or "")
        if name == "terminate":
            continue
        if is_hitl_user_reject(content):
            continue
        if tool_result_is_success(name, content):
            return True
    return False


def apply_hitl_reject_recovery(
    state: dict[str, Any] | None,
    tool_messages: list[ToolMessage] | list[Any] | None,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    根据本轮工具结果更新 ``hitl_reject_count``；达阈值则标 failed 触发 replan，
    若 replan 次数已用尽（或无计划可换）则写入 abandoned 终态。

    ``HITL_REJECT_REPLAN=false`` 时不改计数以外的路由行为：直接返回空补丁
    （拒绝仍只靠 ToolMessage 回喂模型）。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "hitl_reject_replan", True)):
        return {}

    raw = state or {}
    msgs = list(tool_messages or [])
    rejects = count_hitl_rejects(msgs)
    old = int(raw.get("hitl_reject_count") or 0)

    if rejects > 0:
        new_count = old + rejects
    elif _round_has_non_reject_success(msgs):
        new_count = 0
    else:
        new_count = old

    threshold = max(1, int(getattr(s, "hitl_reject_replan_threshold", 3) or 3))
    patch: dict[str, Any] = {"hitl_reject_count": new_count}

    if new_count < threshold:
        return patch

    blockers = (
        f"HITL consecutive rejects>={threshold} (count={new_count}); "
        "need alternate approach"
    )
    plan = Plan.from_state(raw)

    if plan.skipped or not plan.steps:
        patch["status"] = "abandoned"
        patch["end_reason"] = blockers + "; no plan to replan"
        patch["plan_blockers"] = blockers
        return patch

    failed = mark_current_failed(plan)
    failed = replace(failed, blockers=blockers[:500])
    patch.update(failed.to_state_updates())

    merged = {**raw, **patch}
    if should_enter_replan(merged, max_replans=int(s.plan_max_replans)):
        # 留给 route_after_tools → replan；计数在 replan 节点清零
        return patch

    patch["status"] = "abandoned"
    patch["end_reason"] = blockers + f"; replan limit ({s.plan_max_replans}) reached"
    return patch
