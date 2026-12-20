"""MULTI-AGENT-ROUTE T0：难度档位表与调用统计器单测（离线）。"""

from __future__ import annotations

from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from app.config import get_settings
from app.routing import (
    CallStatsHandler,
    parse_difficulty,
    resolve_node_profile,
    resolve_node_tier,
    summarize_records,
    tier_to_profile,
)


def _settings(**update):
    """复制当前配置并覆盖字段，不污染全局缓存。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


def _usage(inp: int, cached: int, out: int, reasoning: int) -> dict:
    """构造 LangChain usage_metadata。"""
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": inp + out,
        "input_token_details": {"cache_read": cached},
        "output_token_details": {"reasoning": reasoning},
    }


# ---------- 档位表 ----------


@pytest.mark.parametrize(
    ("raw", "tier"),
    [
        ("easy", "low"),
        ("MEDIUM", "mid"),
        (" hard ", "high"),
        ("low", "low"),
        ("中", "mid"),
        ("高", "high"),
    ],
)
def test_parse_difficulty_aliases(raw: str, tier: str) -> None:
    """easy/medium/hard、low/mid/high、中文均能解析，忽略大小写与空白。"""
    assert parse_difficulty(raw) == tier


def test_parse_difficulty_unknown_raises() -> None:
    """未知难度写法必须报错。"""
    with pytest.raises(ValueError, match="unknown difficulty"):
        parse_difficulty("super-hard")


def test_tier_to_profile_default_and_override() -> None:
    """默认 low→local、mid/high→deepseek；可经配置覆盖。"""
    s = _settings()
    assert tier_to_profile("low", s) == "local"
    assert tier_to_profile("mid", s) == "deepseek"
    assert tier_to_profile("high", s) == "deepseek"
    s2 = _settings(llm_tier_mid="local")
    assert tier_to_profile("mid", s2) == "local"


def test_node_tier_follows_task_or_fixed() -> None:
    """reason/plan 跟随任务档位；summarize 等固定 low；未登记节点跟随任务档位。"""
    assert resolve_node_tier("reason", "high") == "high"
    assert resolve_node_tier("plan", "mid") == "mid"
    assert resolve_node_tier("summarize", "high") == "low"
    assert resolve_node_tier("explore", "mid") == "low"
    assert resolve_node_tier("some_new_node", "mid") == "mid"


def test_resolve_node_profile_mid_and_low_tasks() -> None:
    """mid 任务：reason 走 deepseek、summarize 走 local；low 任务全部走 local。"""
    s = _settings()
    assert resolve_node_profile("reason", "mid", s) == "deepseek"
    assert resolve_node_profile("summarize", "mid", s) == "local"
    for node in ("reason", "plan", "query_rewrite", "summarize"):
        assert resolve_node_profile(node, "low", s) == "local"


# ---------- 调用统计器 ----------


def test_handler_records_tokens_latency_and_cost() -> None:
    """手动驱动 start/end：记录耗时、缓存命中、思考 token 与人民币花费。"""
    h = CallStatsHandler(node="reason", tier="mid", profile="cloud", model="qwen4-35b-a3b")
    rid = uuid4()
    h.on_chat_model_start({}, [[]], run_id=rid)
    msg = AIMessage(content="ok", usage_metadata=_usage(1_000_000, 400_000, 100_000, 30_000))
    h.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id=rid)

    assert len(h.records) == 1
    r = h.records[0]
    assert (r.node, r.tier, r.profile) == ("reason", "mid", "cloud")
    assert r.input_tokens == 1_000_000
    assert r.cached_input_tokens == 400_000
    assert r.output_tokens == 100_000
    assert r.reasoning_tokens == 30_000
    assert r.latency_s >= 0
    # 60万*0.4 + 40万*0.02 + 10万*2.4 = 0.24 + 0.008 + 0.24
    assert r.cost_cny == 0.488


def test_handler_local_profile_cost_zero() -> None:
    """local 档案花费恒为 0。"""
    h = CallStatsHandler(node="summarize", tier="low", profile="local", model="Qwen2.5-32B-AWQ")
    rid = uuid4()
    h.on_llm_start({}, ["x"], run_id=rid)
    msg = AIMessage(content="ok", usage_metadata=_usage(5000, 0, 300, 0))
    h.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id=rid)
    assert h.records[0].cost_cny == 0.0


def test_handler_falls_back_to_llm_output_token_usage() -> None:
    """消息无 usage_metadata 时，从 llm_output.token_usage 读取。"""
    h = CallStatsHandler(node="reason", tier="mid", profile="cloud", model="qwen4-35b-a3b")
    rid = uuid4()
    h.on_chat_model_start({}, [[]], run_id=rid)
    result = LLMResult(
        generations=[[ChatGeneration(message=AIMessage(content="ok"))]],
        llm_output={
            "token_usage": {
                "prompt_tokens": 2000,
                "completion_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 500},
                "completion_tokens_details": {"reasoning_tokens": 40},
            }
        },
    )
    h.on_llm_end(result, run_id=rid)
    r = h.records[0]
    assert (r.input_tokens, r.cached_input_tokens, r.output_tokens, r.reasoning_tokens) == (2000, 500, 100, 40)


def test_handler_attached_to_real_chat_model_invoke() -> None:
    """挂到真实 LangChain chat 模型对象上，invoke 时自动记录，无需改调用方代码。"""
    shared: list = []
    h = CallStatsHandler(
        node="reason", tier="mid", profile="cloud", model="qwen4-35b-a3b", records=shared
    )
    model = FakeMessagesListChatModel(
        responses=[AIMessage(content="hi", usage_metadata=_usage(1200, 200, 50, 10))],
        callbacks=[h],
    )
    model.invoke("你好")
    assert len(shared) == 1
    assert shared[0].input_tokens == 1200
    assert shared[0].cost_cny is not None


def test_handler_error_does_not_leak_start() -> None:
    """调用失败时清理开始时间，不产生记录。"""
    h = CallStatsHandler(node="reason", tier="mid", profile="cloud", model="qwen4-35b-a3b")
    rid = uuid4()
    h.on_chat_model_start({}, [[]], run_id=rid)
    h.on_llm_error(RuntimeError("boom"), run_id=rid)
    assert h.records == []
    assert not h._starts


def test_summarize_records_total_and_by_tier() -> None:
    """汇总：总计 + 按档位拆分。"""
    shared: list = []
    for tier, profile, model, usage in (
        ("mid", "cloud", "qwen4-35b-a3b", _usage(10_000, 4_000, 500, 100)),
        ("mid", "cloud", "qwen4-35b-a3b", _usage(20_000, 8_000, 700, 200)),
        ("low", "local", "Qwen2.5-32B-AWQ", _usage(3_000, 0, 200, 0)),
    ):
        h = CallStatsHandler(node="n", tier=tier, profile=profile, model=model, records=shared)
        rid = uuid4()
        h.on_chat_model_start({}, [[]], run_id=rid)
        h.on_llm_end(
            LLMResult(generations=[[ChatGeneration(message=AIMessage(content="", usage_metadata=usage))]]),
            run_id=rid,
        )
    s = summarize_records(shared)
    assert s["total"]["calls"] == 3
    assert s["total"]["input_tokens"] == 33_000
    assert s["by_tier"]["mid"]["calls"] == 2
    assert s["by_tier"]["low"]["cost_cny"] == 0.0
    assert s["by_tier"]["mid"]["cost_cny"] > 0
