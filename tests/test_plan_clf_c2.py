"""PLAN-CLF C2：LLM 二分类；坏 JSON / 异常回退规则。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.classify import classify_plan_need_llm
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_llm_classify_need_true():
    """模型返回 need_plan true。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"need_plan": true, "reason": "multi-file coding"}'),
        ]
    )
    v = classify_plan_need_llm("帮我把登录弄好", model)
    assert v.need_plan is True
    assert v.source == "llm"
    assert v.confidence == "high"
    assert "multi-file" in v.reason or "coding" in v.reason


def test_llm_classify_need_false():
    """模型返回 need_plan false。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"need_plan": false, "reason": "concept QA"}'),
        ]
    )
    v = classify_plan_need_llm("什么是 REST", model)
    assert v.need_plan is False
    assert v.source == "llm"


def test_llm_bad_json_falls_back_to_rules():
    """无法解析时回退规则（重构句→rules true）。"""
    model = ScriptedChatModel(responses=[AIMessage(content="not-json-at-all")])
    v = classify_plan_need_llm("请重构代码结构", model)
    assert v.need_plan is True
    assert v.source == "rules"
    assert "llm_parse_fail" in v.signals


def test_llm_wrapped_json_ok():
    """允许输出前后夹杂文字时抽出 JSON。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='Here you go:\n{"need_plan": false, "reason": "chitchat"}\n'),
        ]
    )
    v = classify_plan_need_llm("你好", model)
    assert v.need_plan is False
    assert v.source == "llm"
