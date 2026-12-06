"""MEM-FACADES F4：reason 入口经 SessionMemory 表面过滤。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from app.context.memories import SessionMemory
from app.context.project import build_model_context


def test_reason_path_surface_then_project():
    """
    模拟 reason：先 SessionMemory.surface，再 build_model_context（不再二次过滤）。
    """
    msgs = [
        HumanMessage(content="kept", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="hidden", additional_kwargs={"run_id": "r-bad"}),
        AIMessage(content="reply", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="now", additional_kwargs={"run_id": "r2"}),
    ]
    state = {
        "messages": msgs,
        "committed_run_ids": ["r1"],
        "suppressed_run_ids": ["r-bad"],
        "run_id": "r2",
    }
    session = SessionMemory.from_state(state)
    history = session.surface_messages(current_run_id="r2")
    texts = [getattr(m, "content", "") for m in history]
    assert "hidden" not in texts
    assert "kept" in texts
    assert "now" in texts

    ctx = build_model_context(
        history,
        max_turns=10,
        summary_enabled=False,
        suppressed_run_ids=None,
        committed_run_ids=None,
        current_run_id="",
    )
    out_texts = [getattr(m, "content", "") for m in ctx.messages]
    assert "hidden" not in out_texts
    assert any("kept" in t or "now" in t or "reply" in t for t in out_texts)
