"""硬进度：Plan 结构、工具成功推进、失败不推进、注入硬标记。"""

from __future__ import annotations

from langchain_core.messages import ToolMessage

from app.plan import (
    Plan,
    advance_after_tools,
    advance_plan_from_state,
    tool_result_is_success,
)


def test_from_steps_and_state_roundtrip():
    """from_steps / from_state / to_state_updates 往返一致。"""
    p = Plan.from_steps(["读", "改", "测"], step_index=1)
    assert p.skipped is False
    assert p.step_index == 1
    assert p.statuses == ("done", "in_progress", "pending")
    patch = p.to_state_updates()
    p2 = Plan.from_state(patch)
    assert p2.steps == p.steps
    assert p2.step_index == 1
    assert p2.statuses == p.statuses


def test_empty_and_skipped():
    """空清单与 skip 不推进。"""
    assert Plan.empty_skipped().skipped is True
    assert Plan.from_state({"plan_skipped": True, "plan": []}).skipped is True
    p = advance_after_tools(Plan.empty_skipped(), [("write_file", "ok")])
    assert p.skipped is True
    assert advance_plan_from_state({"plan_skipped": True, "plan": []}, [("x", "ok")]) == {}


def test_success_advances_one_per_tool():
    """每成功一次非 terminate 工具，进度 +1。"""
    p = Plan.from_steps(["a", "b", "c"])
    p1 = advance_after_tools(p, [ToolMessage(content="ok path=a", tool_call_id="1", name="write_file")])
    assert p1.step_index == 1
    assert p1.statuses[0] == "done"
    assert p1.statuses[1] == "in_progress"
    p2 = advance_after_tools(p1, [("str_replace", "ok"), ("read_file", "ok content")])
    assert p2.step_index == 3
    assert p2.is_complete
    assert all(s == "done" for s in p2.statuses)


def test_terminate_does_not_advance():
    """terminate 不计入步推进。"""
    p = Plan.from_steps(["a", "b"])
    p2 = advance_after_tools(
        p,
        [
            ToolMessage(content="terminated:success", tool_call_id="t", name="terminate"),
        ],
    )
    assert p2.step_index == 0
    assert p2.statuses[0] == "in_progress"


def test_failure_marks_failed_and_stops():
    """失败标 failed 且本轮不再推进。"""
    p = Plan.from_steps(["a", "b", "c"])
    p2 = advance_after_tools(
        p,
        [
            ("write_file", "ok"),
            ("run_shell", "error: boom"),
            ("read_file", "ok"),
        ],
    )
    assert p2.step_index == 1
    assert p2.statuses[0] == "done"
    assert p2.statuses[1] == "failed"
    assert p2.statuses[2] == "pending"


def test_index_clamp_and_no_overshoot():
    """已完成后再成功工具不越界。"""
    p = Plan.from_steps(["a", "b"], step_index=2)
    assert p.step_index == 2
    p2 = advance_after_tools(p, [("write_file", "ok")])
    assert p2.step_index == 2
    assert p2.is_complete


def test_tool_result_is_success_rules():
    """成功/失败判定规则。"""
    assert tool_result_is_success("write_file", "ok path=x") is True
    assert tool_result_is_success("run_shell", "error: x") is False
    assert tool_result_is_success("semantic_search", "semantic_search: error: empty") is False
    assert tool_result_is_success("add", "") is True


def test_format_for_prompt_hard_marks():
    """硬注入含 done / 当前箭头 / Plan 为准说明。"""
    p = Plan.from_steps(["读文件", "改代码", "跑测试"], step_index=1)
    text = p.format_for_prompt()
    assert "[done] 1. 读文件" in text
    assert "→ 2. 改代码" in text
    assert "[ ] 3. 跑测试" in text
    assert "source of truth" in text.lower() or "must not override" in text
    assert "Plan version=1" in text
    assert "replan_count=0" in text
    assert Plan.empty_skipped().format_for_prompt() == ""


def test_format_plan_context_uses_hard_marks():
    """reason 用的 format_plan_context 已切到硬进度文案。"""
    from app.plan import format_plan_context

    text = format_plan_context(
        plan=["读", "改", "测"],
        plan_skipped=False,
        plan_step_index=1,
        plan_status=["done", "in_progress", "pending"],
    )
    assert "[done] 1. 读" in text
    assert "→ 2. 改" in text
    assert "soft" not in text.lower()
    assert "Suggested focus index" not in text


def test_advance_plan_from_state_patch():
    """state 补丁可直接合并。"""
    state = {
        "plan": ["a", "b"],
        "plan_skipped": False,
        "plan_step_index": 0,
    }
    patch = advance_plan_from_state(state, [("grep", "ok hits")])
    assert patch["plan_step_index"] == 1
    assert patch["plan_status"][0] == "done"
    assert patch["plan_skipped"] is False


def test_tools_node_writes_plan_progress():
    """假模型图：有 plan 时成功工具会推进 plan_step_index。"""
    from langchain_core.messages import AIMessage

    from app.manus import run_manus
    from app.tools.local_tools import get_phase1_tools
    from tests.test_phase1_manus_graph import ScriptedChatModel

    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"steps":["一步","二步","三步"]}'),
            AIMessage(
                content="t1",
                tool_calls=[
                    {
                        "name": "add",
                        "args": {"a": 1, "b": 1},
                        "id": "a1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="t2",
                tool_calls=[
                    {
                        "name": "add",
                        "args": {"a": 2, "b": 2},
                        "id": "a2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "ok"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="完成。"),
        ]
    )
    out = run_manus(
        "请实现写文件功能并修复相关测试",
        model=model,
        max_steps=8,
        tools=get_phase1_tools(),
    )
    assert out["status"] == "completed"
    assert out["plan_skipped"] is False
    # 两次成功 add → index 2；terminate 不推进
    assert out["plan_step_index"] == 2
    assert out["plan_status"][:2] == ["done", "done"]
    assert "plan_progress" in "\n".join(out["step_logs"])
