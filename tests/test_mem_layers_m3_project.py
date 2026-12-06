"""MEM-LAYERS M3：模型入口投影 = 已提交 ∪ 本轮短期。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.project import build_model_context
from app.context.surface import filter_surface_messages


def test_in_progress_keeps_current_run_short_term():
    """进行中：当前 run 短期可见，即使尚未 committed。"""
    msgs = [
        HumanMessage(content="prev", additional_kwargs={"run_id": "c1"}),
        AIMessage(content="ans"),
        HumanMessage(content="working", additional_kwargs={"run_id": "cur"}),
        AIMessage(content="mid"),
    ]
    out = filter_surface_messages(
        msgs,
        [],
        committed_run_ids=["c1"],
        current_run_id="cur",
    )
    blob = " | ".join(str(m.content) for m in out)
    assert "prev" in blob and "working" in blob and "mid" in blob


def test_uncommitted_other_run_hidden():
    """其它未提交且非当前 run 的段隐藏。"""
    msgs = [
        HumanMessage(content="ghost", additional_kwargs={"run_id": "x"}),
        AIMessage(content="hid"),
        HumanMessage(content="live", additional_kwargs={"run_id": "cur"}),
    ]
    out = filter_surface_messages(
        msgs,
        [],
        committed_run_ids=[],
        current_run_id="cur",
    )
    texts = [m.content for m in out]
    assert texts == ["live"]


def test_cancelled_still_hidden_with_commit_mode():
    """suppress 优先：取消轮不可见。"""
    msgs = [
        HumanMessage(content="bad", additional_kwargs={"run_id": "b"}),
        ToolMessage(content="t", tool_call_id="1", name="echo"),
        HumanMessage(content="ok", additional_kwargs={"run_id": "g"}),
    ]
    out = filter_surface_messages(
        msgs,
        ["b"],
        committed_run_ids=["g"],
        current_run_id="g",
    )
    assert [m.content for m in out if hasattr(m, "content")] == ["ok"]


def test_legacy_none_committed_only_suppress():
    """committed_run_ids is None：仅 suppress，兼容旧线程。"""
    msgs = [
        HumanMessage(content="a", additional_kwargs={"run_id": "1"}),
        HumanMessage(content="b", additional_kwargs={"run_id": "2"}),
    ]
    out = filter_surface_messages(msgs, ["1"], committed_run_ids=None)
    assert [m.content for m in out] == ["b"]


def test_build_model_context_honors_commit_and_current():
    """投影入口接入 committed ∪ current。"""
    msgs = [
        HumanMessage(content="old-uncommitted", additional_kwargs={"run_id": "u"}),
        AIMessage(content="nope"),
        HumanMessage(content="committed", additional_kwargs={"run_id": "c"}),
        AIMessage(content="yes"),
        HumanMessage(content="current", additional_kwargs={"run_id": "n"}),
        AIMessage(content="now"),
    ]
    built = build_model_context(
        msgs,
        max_turns=8,
        summary_enabled=False,
        suppressed_run_ids=[],
        committed_run_ids=["c"],
        current_run_id="n",
    )
    blob = " | ".join(str(m.content) for m in built.messages)
    assert "old-uncommitted" not in blob
    assert "committed" in blob and "current" in blob and "now" in blob
