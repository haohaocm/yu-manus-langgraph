"""V6b：瞬时 vs 逻辑分类 + tools 内重试。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from app.evaluation import classify_tool_outcome, retry_transient_tool_messages
from app.plan import Plan
from app.evaluation.verify_loop import update_plan_after_tools_with_eval


def test_classify_transient_keywords():
    """超时 / 连接类 → transient。"""
    assert classify_tool_outcome("ok exit_code=-1 timed_out=true\n...") == "transient"
    assert classify_tool_outcome("error: Connection refused") == "transient"
    assert classify_tool_outcome("error: Read timed out") == "transient"
    assert classify_tool_outcome("HTTP 503 Service Unavailable") == "transient"


def test_classify_logic_errors():
    """业务/契约失败 → logic。"""
    assert classify_tool_outcome("error: path does not exist: a.txt") == "logic"
    assert classify_tool_outcome("ok exit_code=1 timed_out=false\nfail") == "logic"
    assert classify_tool_outcome("error: old text not found") == "logic"


def test_classify_ok():
    """正常成功 → ok。"""
    assert classify_tool_outcome("ok exit_code=0 timed_out=false\n") == "ok"
    assert classify_tool_outcome("file contents here") == "ok"


def test_retry_transient_then_success():
    """瞬时失败后同节点重跑成功；最终内容为成功串。"""
    calls = {"n": 0}

    @tool
    def flaky(msg: str = "x") -> str:
        """Flaky tool for retry test."""
        calls["n"] += 1
        if calls["n"] < 3:
            return "error: Connection reset by peer"
        return f"ok done {msg}"

    ai = AIMessage(
        content="",
        tool_calls=[
            {"name": "flaky", "args": {"msg": "hi"}, "id": "c1", "type": "tool_call"}
        ],
    )
    first = ToolMessage(
        content="error: Connection reset by peer",
        tool_call_id="c1",
        name="flaky",
    )
    out, logs = retry_transient_tool_messages(
        prior_messages=[ai],
        tool_messages=[first],
        tools=[flaky],
        max_retries=3,
    )
    assert len(out) == 1
    assert out[0].content.startswith("ok done")
    assert calls["n"] == 3
    assert any("transient_retry" in x for x in logs)


def test_logic_failure_not_retried():
    """逻辑错误不重跑。"""
    calls = {"n": 0}

    @tool
    def always_logic(msg: str = "x") -> str:
        """Always logic fail."""
        calls["n"] += 1
        return "error: path does not exist: nope"

    ai = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "always_logic",
                "args": {"msg": "x"},
                "id": "c2",
                "type": "tool_call",
            }
        ],
    )
    first = ToolMessage(
        content="error: path does not exist: nope",
        tool_call_id="c2",
        name="always_logic",
    )
    out, logs = retry_transient_tool_messages(
        prior_messages=[ai],
        tool_messages=[first],
        tools=[always_logic],
        max_retries=3,
    )
    assert out[0].content.startswith("error: path")
    assert calls["n"] == 0
    assert logs == []


def test_transient_success_does_not_bump_step_retry():
    """重试后成功：评价通过且 step_retry_count=0。"""
    plan = Plan.from_steps(["拉数据"])
    state = {**plan.to_state_updates(), "step_retry_count": 0}
    patch = update_plan_after_tools_with_eval(
        state,
        [("mcp_call", "ok payload")],
        max_retries=3,
        advance_mode="eval_pass",
    )
    assert patch["step_retry_count"] == 0
    assert patch["last_eval"]["passed"] is True
