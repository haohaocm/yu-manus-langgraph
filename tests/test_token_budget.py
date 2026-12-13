"""TOK-1 T1/T2：进模 token 估算与裁剪。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.context.token_budget import (
    estimate_messages_tokens,
    estimate_tokens,
    trim_messages_to_budget,
)


def test_estimate_tokens_empty_and_fixed() -> None:
    """空串为 0；定长可复现。"""
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd", chars_per_token=4) == 1
    assert estimate_tokens("a" * 8, chars_per_token=4) == 2
    assert estimate_tokens("a" * 9, chars_per_token=4) == 3


def test_estimate_messages_tokens_sums() -> None:
    """消息列表按 content 加总。"""
    msgs = [
        SystemMessage(content="abcd"),  # 1
        HumanMessage(content="abcdefgh"),  # 2
    ]
    assert estimate_messages_tokens(msgs, chars_per_token=4) == 3


def test_trim_budget_zero_is_noop() -> None:
    """budget<=0 关闭裁剪。"""
    msgs = [
        SystemMessage(content="sys"),
        ToolMessage(content="x" * 4000, tool_call_id="t1", name="echo"),
        HumanMessage(content="next"),
    ]
    r = trim_messages_to_budget(msgs, 0, chars_per_token=4)
    assert r.trimmed is False
    assert r.messages[1].content == msgs[1].content


def test_trim_under_budget_unchanged() -> None:
    """未超限时消息不变。"""
    msgs = [
        SystemMessage(content="sys"),
        HumanMessage(content="q"),
        HumanMessage(content="next"),
    ]
    r = trim_messages_to_budget(msgs, 10_000, chars_per_token=4)
    assert r.trimmed is False
    assert [m.content for m in r.messages] == [m.content for m in msgs]


def test_trim_oversized_tool_keeps_system_and_next() -> None:
    """超大 Tool 被压短；System 与末条 NEXT_STEP 仍在。"""
    big = "Z" * 8000
    msgs = [
        SystemMessage(content="SYSTEM_KEEP"),
        HumanMessage(content="user-question"),
        AIMessage(content="thinking"),
        ToolMessage(content=big, tool_call_id="c1", name="run_shell"),
        HumanMessage(content="NEXT_STEP_KEEP"),
    ]
    before = estimate_messages_tokens(msgs, chars_per_token=4)
    budget = max(80, before // 4)  # 明显小于原文，迫使裁 Tool
    r = trim_messages_to_budget(msgs, budget, chars_per_token=4)
    assert r.trimmed is True
    assert r.tokens_after < r.tokens_before
    assert r.tokens_after <= budget
    assert isinstance(r.messages[0], SystemMessage)
    assert r.messages[0].content == "SYSTEM_KEEP"
    assert isinstance(r.messages[-1], HumanMessage)
    assert r.messages[-1].content == "NEXT_STEP_KEEP"
    tool = next(m for m in r.messages if isinstance(m, ToolMessage))
    assert "trimmed" in str(tool.content).lower()
    assert big not in str(tool.content)
