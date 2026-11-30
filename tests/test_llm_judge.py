"""V8：llm_judge 解析与开关。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.evaluation import evaluate_tool_result, parse_llm_judge_output
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_parse_pass_fail_lines():
    """PASS:/FAIL: 行首可解析。"""
    ok = parse_llm_judge_output("PASS: looks good")
    assert ok.passed and "good" in ok.reason
    bad = parse_llm_judge_output("FAIL: missing assertion")
    assert not bad.passed and "assertion" in bad.reason


def test_parse_json():
    """JSON passed/reason 可解析。"""
    r = parse_llm_judge_output('{"passed": true, "reason": "ok content"}')
    assert r.passed and r.reason == "ok content"


def test_llm_judge_disabled_fails_closed():
    """总开关关：即使 type=llm_judge 也不调模型，判失败。"""
    model = ScriptedChatModel(responses=[AIMessage(content="PASS: should not run")])
    r = evaluate_tool_result(
        tool_name="write_file",
        content="ok written",
        acceptance={"type": "llm_judge", "criteria": "file looks fine"},
        llm=model,
        llm_judge_enabled=False,
    )
    assert not r.passed
    assert "disabled" in r.reason
    assert model.idx == 0


def test_llm_judge_enabled_calls_model():
    """开关开：调用模型并采纳 PASS/FAIL。"""
    model = ScriptedChatModel(responses=[AIMessage(content="PASS: evidence enough")])
    r = evaluate_tool_result(
        tool_name="write_file",
        content="ok path=a.txt",
        acceptance={"type": "llm_judge", "criteria": "wrote target file"},
        llm=model,
        llm_judge_enabled=True,
    )
    assert r.passed
    assert r.rule == "llm_judge"
    assert model.idx == 1

    model2 = ScriptedChatModel(responses=[AIMessage(content="FAIL: wrong file")])
    r2 = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "llm_judge"},
        llm=model2,
        llm_judge_enabled=True,
    )
    assert not r2.passed
    assert "wrong" in r2.reason


def test_rules_path_still_no_llm():
    """主路径 tool_ok 不碰模型。"""
    model = ScriptedChatModel(responses=[AIMessage(content="FAIL: unused")])
    r = evaluate_tool_result(
        tool_name="read_file",
        content="hello",
        acceptance={"type": "tool_ok"},
        llm=model,
        llm_judge_enabled=True,
    )
    assert r.passed and r.rule == "tool_ok"
    assert model.idx == 0
