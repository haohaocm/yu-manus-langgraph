"""CRED-SCORE C2：统一 evaluate_tool_evidence + tools 后处理。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.credibility import (
    apply_cred_to_tool_messages,
    evaluate_tool_evidence,
    parse_semantic_search_hits,
    tool_cred_policy,
)


def _sample_search_content() -> str:
    """构造接近 semantic_search_text 的命中文本。"""
    return (
        "semantic_search hits=2 query='x' mode=workspace alpha=0.5 chunks=10\n"
        "1. score=0.8000 bm25=1.0000 emb=0.5000 path=app/main.py:1-10\n"
        "   preview: hello main\n"
        "2. score=0.0500 bm25=0.1000 emb=0.0500 path=docs/noise.md:1-5\n"
        "   preview: noise\n"
        "hint: use read_file on path for full content"
    )


def test_tool_policy_table():
    """检索打分；读写信任；explore skip；未知 skip。"""
    assert tool_cred_policy("semantic_search") == "score_retrieval"
    assert tool_cred_policy("read_file") == "trust"
    assert tool_cred_policy("explore_codebase") == "skip"
    assert tool_cred_policy("unknown_tool_xyz") == "skip"


def test_parse_semantic_search_hits():
    """能从工具正文解析 path/score。"""
    hits = parse_semantic_search_hits(_sample_search_content())
    assert len(hits) == 2
    assert hits[0]["path"] == "app/main.py"
    assert hits[0]["score"] == 0.8
    assert hits[1]["score"] == 0.05


def test_evaluate_semantic_search_annotates_cred():
    """score_retrieval：正文嵌入 [cred=] 与 cred_summary。"""
    raw = _sample_search_content()
    out = evaluate_tool_evidence("semantic_search", raw, enabled=True)
    assert out.policy == "score_retrieval"
    assert out.changed is True
    assert "[cred=high]" in out.content
    assert "[cred=low]" in out.content
    assert "cred_summary=" in out.content
    assert len(out.scored) == 2


def test_evaluate_trust_and_skip_unchanged():
    """trust/skip 不改写；关闭开关不改写。"""
    body = "file contents here"
    trust = evaluate_tool_evidence("read_file", body)
    assert trust.changed is False
    assert trust.content == body

    skip = evaluate_tool_evidence("explore_codebase", "report...")
    assert skip.changed is False

    disabled = evaluate_tool_evidence(
        "semantic_search",
        _sample_search_content(),
        enabled=False,
    )
    assert disabled.changed is False


def test_apply_cred_to_tool_messages_mixed():
    """后处理只改 semantic_search ToolMessage。"""
    msgs = [
        HumanMessage(content="q"),
        AIMessage(content="", tool_calls=[]),
        ToolMessage(
            content=_sample_search_content(),
            tool_call_id="1",
            name="semantic_search",
        ),
        ToolMessage(
            content="print('ok')",
            tool_call_id="2",
            name="read_file",
        ),
    ]

    class _S:
        cred_score_enabled = True
        cred_high_score_threshold = 0.55
        cred_low_score_threshold = 0.15
        cred_source_allowlist = ""
        cred_source_blocklist = ""

    new_msgs, scored = apply_cred_to_tool_messages(msgs, settings=_S())
    assert "[cred=high]" in str(new_msgs[2].content)
    assert str(new_msgs[3].content) == "print('ok')"
    assert scored
    assert scored[0]["tool"] == "semantic_search"
