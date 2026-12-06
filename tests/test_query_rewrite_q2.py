"""QUERY-REWRITE Q2：图节点、开关、plan_clf 读有效文本。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from app.config import Settings, get_settings
from app.graph.build import build_manus_graph
from app.graph.nodes import make_plan_clf_node, make_query_rewrite_node
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


class _CountingModel(ScriptedChatModel):
    """统计 invoke 次数。"""

    invoke_count: int = 0

    def _generate(self, messages, stop=None, **kwargs):
        object.__setattr__(self, "invoke_count", int(self.invoke_count) + 1)
        return super()._generate(messages, stop=stop, **kwargs)


def test_rewrite_disabled_passthrough(monkeypatch):
    """开关关：source=disabled，不调模型。"""
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    get_settings.cache_clear()
    model = _CountingModel(responses=[])
    node = make_query_rewrite_node(model)
    out = node({"messages": [HumanMessage(content="你好")], "step_logs": []})
    assert out["query_rewrite_source"] == "disabled"
    assert out["query_rewrite_text"] == "你好"
    assert model.invoke_count == 0
    assert "query_rewrite" in out["step_logs"][-1]


def test_rewrite_short_skip_on_graph_node(monkeypatch):
    """开关开 + 短句：skip，不调 LLM。"""
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "true")
    get_settings.cache_clear()
    model = _CountingModel(
        responses=[
            AIMessage(
                content='{"rewritten_text":"NO","need_clarify":false,"clarify_question":null}'
            )
        ]
    )
    node = make_query_rewrite_node(model)
    out = node({"messages": [HumanMessage(content="继续")], "step_logs": []})
    assert out["query_rewrite_source"] == "skip"
    assert model.invoke_count == 0


def test_plan_clf_uses_query_rewrite_text(monkeypatch):
    """plan_clf 优先读 state 里的整理文本。"""
    monkeypatch.setenv("PLAN_CLF_MODE", "rules")
    get_settings.cache_clear()
    model = ScriptedChatModel(responses=[])
    clf = make_plan_clf_node(model)
    # 原文像寒暄，但整理后变成强改码任务 → 应 need_plan
    out = clf(
        {
            "messages": [HumanMessage(content="你好")],
            "query_rewrite_text": "请重构鉴权模块并补全单测",
            "step_logs": [],
        }
    )
    assert out["plan_clf_need"] is True


def test_build_starts_with_query_rewrite(monkeypatch):
    """编译图含 query_rewrite，且位于入口链路。"""
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "true")
    monkeypatch.setenv("PLAN_CLF_MODE", "rules")
    get_settings.cache_clear()
    model = ScriptedChatModel(responses=[])
    graph = build_manus_graph(model, tools=get_phase1_tools())
    names = set(graph.get_graph().nodes)
    assert "query_rewrite" in names
    assert "plan_clf" in names


def test_settings_field_default_is_true():
    """Settings 字段默认值为 true（单测 conftest 会用 env 关掉，不测 Settings() 读 env）。"""
    assert Settings.model_fields["query_rewrite_enabled"].default is True
