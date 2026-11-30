"""重规划：版本字段、replan_with_steps、replan 节点（步骤 A/B）。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from langchain_core.tools import tool

from app.config import get_settings
from app.graph.nodes import make_replan_node, route_after_tools
from app.manus import run_manus
from app.plan import (
    Plan,
    advance_after_tools,
    build_replan_human_message,
    should_enter_replan,
)
from app.prompts import REPLAN_PROMPT
from tests.test_phase1_manus_graph import ScriptedChatModel


@tool
def always_fail(msg: str = "boom") -> str:
    """故意失败的测试工具，返回 error: 前缀。"""
    return f"error: {msg}"


@tool
def terminate(reason: str = "task completed", outcome: str = "success") -> str:
    """结束任务（测试用）。"""
    return f"terminated:outcome={outcome}:reason={reason}"


def test_from_steps_default_version():
    """首版清单 version=1，replan_count=0。"""
    p = Plan.from_steps(["a", "b"])
    assert p.version == 1
    assert p.replan_count == 0
    assert p.blockers == ""
    patch = p.to_state_updates()
    assert patch["plan_version"] == 1
    assert patch["replan_count"] == 0
    assert patch["plan_blockers"] == ""


def test_from_state_roundtrip_version_fields():
    """from_state / to_state_updates 保留版本与 blockers。"""
    p = Plan.from_steps(["读", "改"], version=2, replan_count=1, blockers="tool failed")
    p = advance_after_tools(p, [("write_file", "ok")])
    patch = p.to_state_updates()
    p2 = Plan.from_state(patch)
    assert p2.version == 2
    assert p2.replan_count == 1
    assert p2.blockers == "tool failed"
    assert p2.step_index == 1


def test_from_state_legacy_missing_version():
    """旧 state 无 plan_version 时，有清单则视为 1。"""
    p = Plan.from_state(
        {
            "plan": ["x", "y"],
            "plan_skipped": False,
            "plan_step_index": 0,
        }
    )
    assert p.version == 1
    assert p.replan_count == 0


def test_replan_with_steps_resets_cursor_and_bumps_version():
    """重规划：换表、cursor=0、version+1、replan_count+1、写入 reason。"""
    p = Plan.from_steps(["旧1", "旧2", "旧3"], step_index=1)
    p = advance_after_tools(p, [("run_shell", "error: boom")])
    assert p.statuses[1] == "failed"
    p2 = p.replan_with_steps(
        ["新读", "新改", "新测"],
        reason="step2 tool failed",
    )
    assert p2.skipped is False
    assert list(p2.steps) == ["新读", "新改", "新测"]
    assert p2.step_index == 0
    assert p2.statuses == ("in_progress", "pending", "pending")
    assert p2.version == 2
    assert p2.replan_count == 1
    assert p2.blockers == "step2 tool failed"
    # 入参未改
    assert list(p.steps) == ["旧1", "旧2", "旧3"]


def test_replan_empty_steps_still_counts():
    """新清单为空：skipped，但仍累加 version/count。"""
    p = Plan.from_steps(["a"], version=1, replan_count=0)
    p2 = p.replan_with_steps([], reason="cannot continue")
    assert p2.skipped is True
    assert p2.version == 2
    assert p2.replan_count == 1
    assert p2.blockers == "cannot continue"


def test_double_replan_versions():
    """连续两次重规划 version/count 递增。"""
    p = Plan.from_steps(["a", "b"])
    p = p.replan_with_steps(["c", "d"], reason="r1")
    p = p.replan_with_steps(["e"], reason="r2")
    assert p.version == 3
    assert p.replan_count == 2
    assert list(p.steps) == ["e"]
    assert p.blockers == "r2"


def test_build_replan_human_message_contains_context():
    """Human 侧上下文含目标、旧步骤、失败工具。"""
    base = Plan.from_steps(["读文件", "改代码", "跑测试"], step_index=1)
    failed = advance_after_tools(base, [("run_shell", "error: pytest failed")])
    state = {
        **failed.to_state_updates(),
        "messages": [
            HumanMessage(content="请实现写文件功能并修复相关测试"),
            ToolMessage(
                content="error: pytest failed",
                tool_call_id="t1",
                name="run_shell",
            ),
        ],
    }
    text = build_replan_human_message(state)
    assert "请实现写文件功能并修复相关测试" in text
    assert "[failed]" in text or "改代码" in text
    assert "run_shell" in text
    assert "error: pytest failed" in text
    assert "NEW JSON plan" in text


def test_replan_prompt_rules():
    """系统提示词要求 JSON 与参考失败上下文。"""
    assert "replanning" in REPLAN_PROMPT.lower() or "Replanning" in REPLAN_PROMPT
    assert '{"steps"' in REPLAN_PROMPT or '"steps"' in REPLAN_PROMPT
    assert "failed" in REPLAN_PROMPT.lower()


def test_make_replan_node_writes_new_plan():
    """假模型 replan 节点写出新清单并提升 version。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"steps":["换路径读文件","用 str_replace 修改","再跑 pytest"]}')
        ]
    )
    node = make_replan_node(model)
    old = Plan.from_steps(["读", "改", "测"], step_index=1)
    old = advance_after_tools(old, [("run_shell", "error: boom")])
    state = {
        **old.to_state_updates(),
        "messages": [
            HumanMessage(content="请重构这段代码并跑测试"),
            ToolMessage(content="error: boom", tool_call_id="x", name="run_shell"),
        ],
        "step_logs": [],
        "status": "running",
    }
    out = node(state)
    assert out["plan_skipped"] is False
    assert out["plan"] == ["换路径读文件", "用 str_replace 修改", "再跑 pytest"]
    assert out["plan_version"] == 2
    assert out["replan_count"] == 1
    assert out["plan_step_index"] == 0
    assert out["plan_status"][0] == "in_progress"
    assert any("replan :" in x for x in out["step_logs"])


def test_should_enter_replan_and_route():
    """失败且未超限 → replan；成功或超限 → reason；终态 → summarize。"""
    get_settings.cache_clear()
    failed = Plan.from_steps(["a", "b"])
    failed = advance_after_tools(failed, [("always_fail", "error: x")])
    st = {**failed.to_state_updates(), "status": "running"}
    assert should_enter_replan(st, max_replans=2) is True
    assert route_after_tools(st) == "replan"

    ok = Plan.from_steps(["a", "b"])
    ok = advance_after_tools(ok, [("add", "3.0")])
    st_ok = {**ok.to_state_updates(), "status": "running"}
    assert should_enter_replan(st_ok, max_replans=2) is False
    assert route_after_tools(st_ok) == "reason"

    capped = failed.replan_with_steps(["c"], reason="r1")
    capped = capped.replan_with_steps(["d"], reason="r2")
    capped = advance_after_tools(capped, [("always_fail", "error: again")])
    st_cap = {**capped.to_state_updates(), "status": "running"}
    # replan_count=2 且再次 failed，max=2 → 不再进
    assert capped.replan_count == 2
    assert should_enter_replan(st_cap, max_replans=2) is False
    assert route_after_tools(st_cap) == "reason"

    st_end = {**failed.to_state_updates(), "status": "completed"}
    assert route_after_tools(st_end) == "verify_task"


def test_format_shows_version_after_replan():
    """重规划后注入块含新 version / replan_count。"""
    p = Plan.from_steps(["a", "b"]).replan_with_steps(
        ["x", "y"], reason="tool failed"
    )
    text = p.format_for_prompt()
    assert "Plan version=2" in text
    assert "replan_count=1" in text
    assert "blockers=tool failed" in text
    assert "latest version" in text.lower()


def test_graph_tools_fail_then_replan():
    """整图：同一步评价失败达上限 → replan → 新清单 → 再成功结束。"""
    get_settings.cache_clear()
    fail_call = lambda i: AIMessage(
        content="fail",
        tool_calls=[
            {
                "name": "always_fail",
                "args": {"msg": f"attempt{i}"},
                "id": f"f{i}",
                "type": "tool_call",
            }
        ],
    )
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"steps":["先失败一步","再收尾"]}'),
            # 默认 PLAN_STEP_MAX_RETRIES=3：三次契约失败后标 failed
            fail_call(1),
            fail_call(2),
            fail_call(3),
            # replan 节点
            AIMessage(content='{"steps":["直接 terminate"]}'),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "after replan"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="重规划后已完成。"),
        ]
    )
    out = run_manus(
        "请实现写文件功能并跑测试",
        model=model,
        max_steps=8,
        tools=[always_fail, terminate],
        use_checkpoint=False,
        persist_event_log=False,
    )
    assert out["status"] == "completed"
    assert out["plan_version"] == 2
    assert out["replan_count"] == 1
    assert out["plan"] == ["直接 terminate"]
    logs = "\n".join(out["step_logs"])
    assert "replan :" in logs
