"""CRED-SCORE C3：投影侧极薄 cred 用法提示（reason 不背分策）。"""

from __future__ import annotations

from langchain_core.messages import HumanMessage, ToolMessage

from app.context.credibility import format_cred_usage_hint
from app.context.memories import SessionMemory
from app.context.project import build_model_context


def test_cred_usage_hint_only_when_tags_present():
    """有 [cred=] 才出用法句；无标记则空。"""
    empty = format_cred_usage_hint([HumanMessage(content="hello")])
    assert empty == ""

    tagged = format_cred_usage_hint(
        [
            ToolMessage(
                content="[cred=low] 1. score=0.1 path=a.py:1-2",
                tool_call_id="t1",
                name="semantic_search",
            )
        ]
    )
    assert "cred_usage" in tagged
    assert "cred=low" in tagged


def test_surface_and_project_keep_cred_tags():
    """surface + build_model_context 后 Tool 正文里的 cred 标记仍在。"""
    msgs = [
        HumanMessage(
            content="find main",
            additional_kwargs={"run_id": "r1"},
        ),
        ToolMessage(
            content=(
                "semantic_search hits=1\n"
                "[cred=high] 1. score=0.9000 bm25=1 path=app/main.py:1-8\n"
                "   preview: def main"
            ),
            tool_call_id="c1",
            name="semantic_search",
            additional_kwargs={"run_id": "r1"},
        ),
    ]
    session = SessionMemory(
        messages=msgs,
        committed_run_ids=["r1"],
        commit_mode=True,
    )
    history = session.surface_messages(current_run_id="r1")
    assert any("[cred=high]" in str(getattr(m, "content", "")) for m in history)

    ctx = build_model_context(
        history,
        max_turns=10,
        summary_enabled=False,
        suppressed_run_ids=None,
        committed_run_ids=None,
    )
    blob = "\n".join(str(getattr(m, "content", "")) for m in ctx.messages)
    assert "[cred=high]" in blob
