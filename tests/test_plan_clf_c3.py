"""PLAN-CLF C3：hybrid 入口；clear 不调 LLM。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from app.classify import classify_plan_need
from app.config import Settings, get_settings
from app.graph.nodes import make_plan_clf_node, route_after_plan_clf
from tests.test_phase1_manus_graph import ScriptedChatModel


class _CountingModel(ScriptedChatModel):
    """统计 ``_generate`` 次数的假模型（对应 invoke）。"""

    invoke_count: int = 0

    def _generate(self, messages, stop=None, **kwargs):
        object.__setattr__(self, "invoke_count", int(self.invoke_count) + 1)
        return super()._generate(messages, stop=stop, **kwargs)


def test_hybrid_clear_complex_skips_llm(monkeypatch):
    """高置信复杂：不调用模型。"""
    monkeypatch.setenv("PLAN_CLF_MODE", "hybrid")
    get_settings.cache_clear()
    model = _CountingModel(
        responses=[AIMessage(content='{"need_plan": false, "reason": "should not run"}')]
    )
    v = classify_plan_need(
        "请重构代码结构",
        model=model,
        settings=Settings(plan_clf_mode="hybrid"),
    )
    assert v.need_plan is True
    assert v.source == "rules"
    assert v.confidence == "high"
    assert model.invoke_count == 0


def test_hybrid_ambiguous_calls_llm(monkeypatch):
    """低置信：调用 LLM 并以之为准。"""
    monkeypatch.setenv("PLAN_CLF_MODE", "hybrid")
    get_settings.cache_clear()
    model = _CountingModel(
        responses=[AIMessage(content='{"need_plan": true, "reason": "needs work"}')]
    )
    v = classify_plan_need(
        "帮我把登录弄好",
        model=model,
        settings=Settings(plan_clf_mode="hybrid"),
    )
    assert v.need_plan is True
    assert v.source == "llm"
    assert model.invoke_count == 1


def test_plan_clf_node_and_route(monkeypatch):
    """节点写入 state；路由读 plan_clf_need。"""
    monkeypatch.setenv("PLAN_CLF_MODE", "rules")
    get_settings.cache_clear()
    model = ScriptedChatModel(responses=[])
    node = make_plan_clf_node(model)
    out = node(
        {
            "messages": [HumanMessage(content="请重构代码结构")],
            "step_logs": [],
        }
    )
    assert out["plan_clf_need"] is True
    assert "plan_clf" in out["step_logs"][-1]
    assert route_after_plan_clf(out) == "plan"
    out2 = node(
        {
            "messages": [HumanMessage(content="你好")],
            "step_logs": [],
        }
    )
    assert out2["plan_clf_need"] is False
    assert route_after_plan_clf(out2) == "reason"
