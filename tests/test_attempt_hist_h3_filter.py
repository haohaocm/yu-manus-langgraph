"""ATTEMPT-HIST H3：表面过滤 + 投影近窗不含取消轮。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.project import build_model_context
from app.context.surface import filter_surface_messages, message_run_id


def _hm(text: str, run_id: str = "") -> HumanMessage:
    """带可选 run_id 的用户消息。"""
    if run_id:
        return HumanMessage(content=text, additional_kwargs={"run_id": run_id})
    return HumanMessage(content=text)


def test_message_run_id():
    """从 additional_kwargs 读 run_id。"""
    assert message_run_id(_hm("a", "r1")) == "r1"
    assert message_run_id(_hm("b")) == ""


def test_filter_drops_suppressed_segment():
    """被抑 Human 到下一可见 Human 整段去掉。"""
    msgs = [
        _hm("cancel-me", "bad"),
        AIMessage(content="thinking"),
        ToolMessage(content="t", tool_call_id="1", name="echo"),
        _hm("continue", "good"),
        AIMessage(content="ok"),
    ]
    out = filter_surface_messages(msgs, ["bad"])
    texts = [getattr(m, "content", None) for m in out]
    assert texts == ["continue", "ok"]
    assert "cancel-me" not in texts
    assert "thinking" not in texts


def test_filter_empty_suppress_is_noop():
    """空名单不改消息。"""
    msgs = [_hm("a", "r1"), AIMessage(content="b")]
    assert filter_surface_messages(msgs, []) == msgs
    assert filter_surface_messages(msgs, None) == msgs


def test_filter_keeps_untagged_human():
    """无 run_id 的 Human 视为可见，可结束隐藏段。"""
    msgs = [
        _hm("bad", "x"),
        AIMessage(content="hid"),
        _hm("legacy"),
        AIMessage(content="show"),
    ]
    out = filter_surface_messages(msgs, ["x"])
    assert [m.content for m in out if hasattr(m, "content")] == ["legacy", "show"]


def test_build_model_context_hides_cancelled_run():
    """投影近窗看不到取消轮正文。"""
    msgs = [
        _hm("stopped task", "run-a"),
        AIMessage(
            content="mid",
            tool_calls=[{"id": "t1", "name": "echo", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content="partial", tool_call_id="t1", name="echo"),
        _hm("new ask", "run-b"),
        AIMessage(content="answer-b"),
    ]
    built = build_model_context(
        msgs,
        max_turns=5,
        summary_enabled=False,
        suppressed_run_ids=["run-a"],
    )
    blob = " | ".join(str(m.content) for m in built.messages)
    assert "stopped task" not in blob
    assert "partial" not in blob
    assert "new ask" in blob
    assert "answer-b" in blob
