"""MULTI-AGENT-ROUTE T1：路由调用器 TierInvoker 单测（离线，假模型）。"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI

from app.config import get_settings
from app.routing import CallStatsHandler, TierInvoker


def _settings(**update):
    """复制当前配置并覆盖字段，不污染全局缓存。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


class _FakeFactory:
    """假模型工厂：记录每次建模用的 profile，返回带 usage 的假 chat 模型。"""

    def __init__(self) -> None:
        self.built: list[str] = []

    def __call__(self, profile: str, callbacks: list[Any]) -> FakeMessagesListChatModel:
        """按 profile 返回固定回复，回复内容标明来自哪个档案。"""
        self.built.append(profile)
        usage = {
            "input_tokens": 1000,
            "output_tokens": 100,
            "total_tokens": 1100,
            "input_token_details": {"cache_read": 200},
            "output_token_details": {"reasoning": 20},
        }
        reply = AIMessage(content=f"from-{profile}", usage_metadata=usage)
        return FakeMessagesListChatModel(responses=[reply] * 20, callbacks=callbacks)


@pytest.fixture
def invoker_and_factory():
    """默认档位映射（low→local、mid/high→deepseek）+ 假工厂。"""
    factory = _FakeFactory()
    return TierInvoker(_settings(), model_factory=factory), factory


def test_route_decisions(invoker_and_factory) -> None:
    """只决策：reason 跟随任务难度，summarize 恒为 low/local。"""
    inv, _ = invoker_and_factory
    assert inv.route("low", "reason") == ("low", "local")
    assert inv.route("mid", "reason") == ("mid", "deepseek")
    assert inv.route("hard", "reason") == ("high", "deepseek")
    assert inv.route("high", "summarize") == ("low", "local")


def test_invoke_three_args_routes_to_profile(invoker_and_factory) -> None:
    """invoke(prompt, 难度, 节点名)：low 任务 reason 走 local，mid 任务走 deepseek，summarize 恒走 local。"""
    inv, _ = invoker_and_factory
    assert inv.invoke("修复 bug", "low", "reason").content == "from-local"
    assert inv.invoke([HumanMessage("修复 bug")], "mid", "reason").content == "from-deepseek"
    assert inv.invoke("总结一下", "high", "summarize").content == "from-local"


def test_invoke_unknown_tier_raises(invoker_and_factory) -> None:
    """难度写错直接报错，不调用模型。"""
    inv, factory = invoker_and_factory
    with pytest.raises(ValueError, match="unknown difficulty"):
        inv.invoke("x", "super-hard", "reason")
    assert factory.built == []


def test_model_cached_per_node_and_tier(invoker_and_factory) -> None:
    """同「节点 + 实际档位」只建一次模型；不同节点各建各的。"""
    inv, factory = invoker_and_factory
    m1 = inv.model_for("mid", "reason")
    m2 = inv.model_for("medium", "reason")
    assert m1 is m2
    inv.model_for("mid", "summarize")
    inv.model_for("high", "summarize")  # summarize 实际档位都是 low → 复用
    assert factory.built == ["deepseek", "local"]


def test_records_carry_node_tier_profile_and_cost(invoker_and_factory) -> None:
    """每次调用写一条记录：节点、实际档位、档案、token、花费；local 花费为 0。"""
    inv, _ = invoker_and_factory
    inv.invoke("a", "mid", "reason")
    inv.invoke("b", "mid", "summarize")
    assert len(inv.records) == 2
    cloud, local = inv.records
    assert (cloud.node, cloud.tier, cloud.profile) == ("reason", "mid", "deepseek")
    assert (local.node, local.tier, local.profile) == ("summarize", "low", "local")
    assert cloud.input_tokens == 1000 and cloud.cached_input_tokens == 200
    assert cloud.cost_cny and cloud.cost_cny > 0
    assert local.cost_cny == 0.0
    s = inv.summary()
    assert s["total"]["calls"] == 2
    assert set(s["by_tier"]) == {"mid", "low"}


def test_stats_still_recorded_after_bind(invoker_and_factory) -> None:
    """节点在 model_for 结果上再 bind（如 bind_tools）后调用，统计照常记录。"""
    inv, _ = invoker_and_factory
    bound = inv.model_for("mid", "reason").bind(stop=["\n\n"])
    bound.invoke("x")
    assert len(inv.records) == 1
    assert inv.records[0].node == "reason"


def test_default_factory_builds_chat_openai_with_callback() -> None:
    """默认工厂（不注入）：low 建本地 ChatOpenAI，mid 建云端，均挂统计回调；不发网络请求。"""
    s = _settings()
    inv = TierInvoker(s)
    local = inv.model_for("low", "reason")
    cloud = inv.model_for("mid", "reason")
    assert isinstance(local, ChatOpenAI) and isinstance(cloud, ChatOpenAI)
    assert local.model_name == s.local_model_name
    assert cloud.model_name == s.deepseek_model_name
    assert any(isinstance(cb, CallStatsHandler) for cb in local.callbacks)
    assert any(isinstance(cb, CallStatsHandler) for cb in cloud.callbacks)
