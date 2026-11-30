"""HITL-DYN D4：连续拒绝计数 → replan；replan 用尽 → abandoned。"""

from __future__ import annotations

from langchain_core.messages import ToolMessage

from app.config import Settings
from app.graph.nodes import route_after_tools
from app.hitl.reject_recovery import (
    apply_hitl_reject_recovery,
    count_hitl_rejects,
    is_hitl_user_reject,
)
from app.plan.replan import should_enter_replan


def _settings(**kwargs) -> Settings:
    """构造仅覆盖 HITL/replan 相关字段的 Settings。"""
    base = dict(
        hitl_reject_replan=True,
        hitl_reject_replan_threshold=3,
        plan_max_replans=2,
    )
    base.update(kwargs)
    return Settings(**base)


def _reject_msg(tool: str = "write_file") -> ToolMessage:
    return ToolMessage(
        content="error: user rejected tool write_file. note=no. Please choose another approach or ask the user.",
        tool_call_id="r1",
        name=tool,
    )


def test_is_hitl_user_reject_detects_gate_text():
    assert is_hitl_user_reject(
        "error: user rejected tool write_file. Please choose another approach."
    )
    assert not is_hitl_user_reject("error: hard_deny: blocked")
    assert not is_hitl_user_reject("ok written")


def test_count_and_increment_below_threshold():
    """拒 1～2 次只加计数，不标 failed。"""
    st = {
        "plan": ["写文件"],
        "plan_skipped": False,
        "plan_step_index": 0,
        "plan_status": ["in_progress"],
        "plan_version": 1,
        "replan_count": 0,
        "hitl_reject_count": 0,
    }
    p1 = apply_hitl_reject_recovery(st, [_reject_msg()], settings=_settings())
    assert p1["hitl_reject_count"] == 1
    assert "failed" not in (p1.get("plan_status") or [])

    st2 = {**st, **p1}
    p2 = apply_hitl_reject_recovery(st2, [_reject_msg()], settings=_settings())
    assert p2["hitl_reject_count"] == 2
    assert "failed" not in (p2.get("plan_status") or [])


def test_third_reject_marks_failed_for_replan():
    """第 3 次拒绝：标 failed，且可进 replan。"""
    st = {
        "plan": ["写文件", "收尾"],
        "plan_skipped": False,
        "plan_step_index": 0,
        "plan_status": ["in_progress", "pending"],
        "plan_version": 1,
        "replan_count": 0,
        "hitl_reject_count": 2,
    }
    patch = apply_hitl_reject_recovery(st, [_reject_msg()], settings=_settings())
    assert patch["hitl_reject_count"] == 3
    assert patch["plan_status"][0] == "failed"
    assert "HITL consecutive rejects" in (patch.get("plan_blockers") or "")
    merged = {**st, **patch}
    assert should_enter_replan(merged, max_replans=2) is True
    assert route_after_tools(merged) == "replan"
    assert patch.get("status") != "abandoned"


def test_third_reject_with_replan_exhausted_abandons():
    """已达 plan_max_replans 再连拒满额 → abandoned。"""
    st = {
        "plan": ["写文件"],
        "plan_skipped": False,
        "plan_step_index": 0,
        "plan_status": ["in_progress"],
        "plan_version": 3,
        "replan_count": 2,
        "hitl_reject_count": 2,
    }
    patch = apply_hitl_reject_recovery(
        st, [_reject_msg()], settings=_settings(plan_max_replans=2)
    )
    assert patch["hitl_reject_count"] == 3
    assert patch.get("status") == "abandoned"
    assert "replan limit" in (patch.get("end_reason") or "")
    merged = {**st, **patch}
    assert route_after_tools(merged) == "verify_task"


def test_no_plan_abandons_at_threshold():
    """无计划时连拒满额直接 abandoned。"""
    st = {"plan_skipped": True, "plan": [], "hitl_reject_count": 2}
    patch = apply_hitl_reject_recovery(st, [_reject_msg()], settings=_settings())
    assert patch["status"] == "abandoned"
    assert "no plan" in (patch.get("end_reason") or "")


def test_success_resets_reject_count():
    """非拒绝的成功工具结果打断连续拒绝。"""
    st = {"hitl_reject_count": 2, "plan_skipped": True, "plan": []}
    ok = ToolMessage(content="hello", tool_call_id="t1", name="read_file")
    patch = apply_hitl_reject_recovery(st, [ok], settings=_settings())
    assert patch["hitl_reject_count"] == 0


def test_switch_off_returns_empty():
    """HITL_REJECT_REPLAN=false 不改 state。"""
    st = {"hitl_reject_count": 2}
    patch = apply_hitl_reject_recovery(
        st, [_reject_msg()], settings=_settings(hitl_reject_replan=False)
    )
    assert patch == {}


def test_count_hitl_rejects_helper():
    assert count_hitl_rejects([_reject_msg(), _reject_msg()]) == 2
