"""
V9：验证环回归清单（离线）。

覆盖：规则评价、轻读门控、瞬时重试、任务门禁、llm_judge 解析。
"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from app.evaluation import (
    acceptance_for_step,
    classify_tool_outcome,
    evaluate_tool_result,
    parse_llm_judge_output,
    retry_transient_tool_messages,
    update_plan_after_tools_with_eval,
    verify_task,
)
from app.plan import Plan
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_v9_rule_and_light_read(tmp_path: Path):
    """规则正反例 + 纯读降级。"""
    assert evaluate_tool_result(
        tool_name="run_shell",
        content="exit_code=0\nok",
        acceptance={"type": "shell_exit_zero"},
    ).passed
    assert not evaluate_tool_result(
        tool_name="run_shell",
        content="exit_code=2\nbad",
        acceptance={"type": "shell_exit_zero"},
    ).passed

    plan = Plan.from_steps(["读"])
    acc = acceptance_for_step(
        plan,
        tool_name="read_file",
        plan_acceptance=[{"type": "file_contains", "path": "a", "text": "x"}],
        light_read_gate=True,
    )
    assert acc == {"type": "tool_ok"}

    f = tmp_path / "a.txt"
    f.write_text("hi", encoding="utf-8")
    assert evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_exists", "path": "a.txt"},
        workspace_root=tmp_path,
    ).passed


def test_v9_transient_then_logic():
    """瞬时可重试；逻辑不重试。"""
    assert classify_tool_outcome("timed_out=true") == "transient"
    assert classify_tool_outcome("error: path does not exist") == "logic"

    n = {"c": 0}

    @tool
    def flaky(x: str = "1") -> str:
        """flaky."""
        n["c"] += 1
        return "ok" if n["c"] > 1 else "error: ETIMEDOUT"

    ai = AIMessage(
        content="",
        tool_calls=[{"name": "flaky", "args": {"x": "1"}, "id": "1", "type": "tool_call"}],
    )
    out, _ = retry_transient_tool_messages(
        prior_messages=[ai],
        tool_messages=[
            ToolMessage(content="error: ETIMEDOUT", tool_call_id="1", name="flaky")
        ],
        tools=[flaky],
        max_retries=2,
    )
    assert out[0].content == "ok"


def test_v9_verify_task_and_llm_judge():
    """任务门禁 + llm_judge 开关语义。"""
    plan = Plan.from_steps(["a"])
    bad = verify_task(
        {**plan.to_state_updates(), "status": "completed"},
        enabled=True,
        require_tests=False,
    )
    assert not bad.passed

    assert parse_llm_judge_output("PASS: ok").passed
    model = ScriptedChatModel(responses=[AIMessage(content="FAIL: no")])
    er = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "llm_judge"},
        llm=model,
        llm_judge_enabled=True,
    )
    assert not er.passed

    plan2 = Plan.from_steps(["写"])
    patch = update_plan_after_tools_with_eval(
        {**plan2.to_state_updates(), "step_retry_count": 0},
        [("write_file", "ok")],
        light_read_gate=True,
    )
    assert patch.get("plan_step_index") == 1
