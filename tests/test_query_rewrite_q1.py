"""QUERY-REWRITE Q1：归一化 / 规则 / LLM / hybrid（不挂图）。"""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage

from app.rewrite import (
    normalize_query,
    rewrite_query,
    rewrite_query_llm,
    rewrite_query_rules,
)
from tests.test_phase1_manus_graph import ScriptedChatModel

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "query_rewrite_samples.jsonl"


class _CountingModel(ScriptedChatModel):
    """统计 invoke（_generate）次数。"""

    invoke_count: int = 0

    def _generate(self, messages, stop=None, **kwargs):
        object.__setattr__(self, "invoke_count", int(self.invoke_count) + 1)
        return super()._generate(messages, stop=stop, **kwargs)


def _load_samples() -> list[dict]:
    """读取 jsonl 样例。"""
    rows: list[dict] = []
    for line in _FIXTURES.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def test_normalize_collapses_space_and_punct():
    """空白与全角标点被归一。"""
    out = normalize_query("  帮我\u3000看看！！  ")
    assert "  " not in out
    assert "\u3000" not in out
    assert not out.endswith("!!")


def test_normalize_strips_leading_filler():
    """句首口头填料被去掉。"""
    out = normalize_query("嗯那个就是把测试补上然后跑 pytest")
    assert not out.startswith("嗯")
    assert "pytest" in out


def test_rules_short_skip_no_llm_needed():
    """少于 10 字：高置信 skip。"""
    v = rewrite_query_rules("你好")
    assert v.confidence == "high"
    assert v.source == "skip"
    assert v.rewritten_text == "你好"
    assert v.need_clarify is False


def test_rules_greeting_and_ack():
    """寒暄与确认整句 skip。"""
    g = rewrite_query_rules("Thank you!!!")
    assert g.source == "skip"
    assert "greeting" in g.signals or g.reason.startswith("greeting")
    a = rewrite_query_rules("好的")
    assert a.source == "skip"
    assert a.reason.startswith("ack") or "ack" in a.signals


def test_rules_destructive_vague_clarify_without_llm():
    """模糊删除：规则高置信澄清。"""
    v = rewrite_query_rules("请帮我把那个文件删了谢谢")
    assert v.confidence == "high"
    assert v.source == "rules"
    assert v.need_clarify is True
    assert v.clarify_question


def test_rules_destructive_with_path_goes_llm_band():
    """带路径的删除：不走规则澄清，留给 LLM 带。"""
    text = "删除 artifacts/agent_workspace/notes.md 这个文件"
    v = rewrite_query_rules(text)
    assert v.confidence == "low"
    assert v.need_clarify is False


def test_rules_long_is_low_confidence():
    """够长普通任务：规则不定案，留给 LLM。"""
    text = "帮我把登录接口的错误处理补全一下，别改现有 URL"
    v = rewrite_query_rules(text)
    assert v.confidence == "low"
    assert v.source == "rules"
    assert "登录" in v.rewritten_text


def test_fixture_skip_rows():
    """样例中 expect skip 的均被规则 skip。"""
    for row in _load_samples():
        if row["expect_action"] != "skip":
            continue
        v = rewrite_query_rules(row["input"])
        assert v.source == "skip", row["id"]
        assert v.confidence == "high", row["id"]


def test_hybrid_short_skips_llm():
    """短句 hybrid 不调模型。"""
    model = _CountingModel(
        responses=[
            AIMessage(
                content='{"rewritten_text":"SHOULD_NOT","need_clarify":false,"clarify_question":null}'
            )
        ]
    )
    v = rewrite_query("继续", model=model)
    assert v.source == "skip"
    assert model.invoke_count == 0


def test_hybrid_vague_delete_skips_llm():
    """规则澄清路径不调 LLM。"""
    model = _CountingModel(
        responses=[
            AIMessage(
                content='{"rewritten_text":"SHOULD_NOT","need_clarify":false,"clarify_question":null}'
            )
        ]
    )
    v = rewrite_query("把那个文件删了吧谢谢", model=model)
    assert model.invoke_count == 0
    assert v.need_clarify is True
    assert v.source == "rules"


def test_hybrid_long_calls_llm_success():
    """长句调 LLM，采用改写结果。"""
    model = _CountingModel(
        responses=[
            AIMessage(
                content=(
                    '{"rewritten_text":"补全登录接口错误处理，不修改现有 URL",'
                    '"need_clarify":false,"clarify_question":null}'
                )
            )
        ]
    )
    text = "帮我把登录接口的错误处理补全一下，别改现有 URL"
    v = rewrite_query(text, model=model)
    assert model.invoke_count == 1
    assert v.source == "llm"
    assert "登录" in v.rewritten_text
    assert v.need_clarify is False


def test_llm_parse_fail_falls_back_to_original():
    """解析失败回退原文。"""
    model = ScriptedChatModel(responses=[AIMessage(content="not-json-at-all")])
    text = "查一下 UserService 里 validateToken 为啥返回 401"
    v = rewrite_query_llm(text, model)
    assert v.rewritten_text == text.strip()
    assert "parse_fail" in v.reason
    assert v.source == "llm"


def test_hybrid_without_model_keeps_normalized_placeholder():
    """无 model 时低置信不崩溃；正文为归一化结果。"""
    text = "嗯那个就是把测试补上然后跑 pytest"
    v = rewrite_query(text, model=None)
    assert v.confidence == "low"
    assert v.rewritten_text == normalize_query(text)
    assert not v.rewritten_text.startswith("嗯")
