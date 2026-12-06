"""SUBAGENT-EXP E3：route_search 的 rules / llm / hybrid。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.config import Settings
from app.search.explore_route import route_search, route_search_rules
from app.tools.explore_tools import (
    clear_last_explore_report,
    explore_codebase,
    set_explore_model_override,
)
from tests.test_phase1_manus_graph import ScriptedChatModel


class _CountingModel(ScriptedChatModel):
    """统计 invoke 次数。"""

    invoke_count: int = 0

    def _generate(self, messages, stop=None, **kwargs):
        object.__setattr__(self, "invoke_count", int(self.invoke_count) + 1)
        return super()._generate(messages, stop=stop, **kwargs)


def test_rules_mode_never_calls_llm():
    """默认 rules：即使传入 model 也不调用。"""
    model = _CountingModel(
        responses=[AIMessage(content='{"kind":"explore","reason":"should not run"}')]
    )
    v = route_search(
        "hybrid_alpha 默认值是多少",
        model=model,
        settings=Settings(search_route_mode="rules"),
    )
    assert v.kind == "small"
    assert v.source == "rules"
    assert model.invoke_count == 0


def test_hybrid_high_confidence_skips_llm():
    """hybrid + 强 explore：不调 LLM。"""
    model = _CountingModel(
        responses=[AIMessage(content='{"kind":"small","reason":"no"}')]
    )
    v = route_search(
        "梳理整个仓库的 HITL 链路",
        model=model,
        settings=Settings(search_route_mode="hybrid"),
    )
    assert v.kind == "explore"
    assert v.confidence == "high"
    assert v.source == "rules"
    assert model.invoke_count == 0


def test_hybrid_low_confidence_calls_llm():
    """hybrid + 低置信：调用 LLM。"""
    model = _CountingModel(
        responses=[AIMessage(content='{"kind":"explore","reason":"needs multi-hop"}')]
    )
    v = route_search(
        "登录相关代码大概在哪一带",
        model=model,
        settings=Settings(search_route_mode="hybrid"),
    )
    assert v.kind == "explore"
    assert v.source == "llm"
    assert model.invoke_count == 1


def test_llm_mode_uses_model():
    """llm 模式以模型为准。"""
    model = _CountingModel(
        responses=[AIMessage(content='{"kind":"small","reason":"narrow"}')]
    )
    v = route_search(
        "梳理整个仓库",
        model=model,
        settings=Settings(search_route_mode="llm"),
    )
    assert v.kind == "small"
    assert v.source == "llm"
    assert model.invoke_count == 1


def test_soft_explore_is_low_confidence():
    """软 explore 信号为低置信，供 hybrid 使用。"""
    v = route_search_rules("plan_clf 在哪些地方被用到，相关的文件有哪些")
    assert v.kind == "explore"
    assert v.confidence == "low"


def test_explore_tool_skips_when_routed_small(monkeypatch):
    """explore_codebase 在路由为 small 时跳过 run_explore。"""
    monkeypatch.setenv("SEARCH_ROUTE_MODE", "rules")
    from app.config import get_settings

    get_settings.cache_clear()
    clear_last_explore_report()
    # 即使注入模型，也不应因 explore 循环被消耗（路由 small 后直接返回）
    model = _CountingModel(responses=[])
    set_explore_model_override(model)
    text = explore_codebase.invoke({"goal": "读一下 app/search/hybrid.py"})
    set_explore_model_override(None)
    assert "route=small" in text or "skipped" in text
    assert model.invoke_count == 0
