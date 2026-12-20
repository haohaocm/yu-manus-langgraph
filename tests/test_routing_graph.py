"""MULTI-AGENT-ROUTE T2：路由接入图与 run_manus（离线，脚本化假模型）。"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.config import get_settings
from app.graph.build import build_manus_graph
from app.manus import _resolve_route, run_manus
from app.routing import TierInvoker
from app.routing.context import RouteContext, current_route, use_route
from app.tools import explore_tools
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel

_USAGE = {
    "input_tokens": 1000,
    "output_tokens": 50,
    "total_tokens": 1050,
    "input_token_details": {"cache_read": 100},
    "output_token_details": {"reasoning": 0},
}


def _tool_call(name: str, args: dict, cid: str) -> AIMessage:
    """构造一条带 tool_call 的 AI 回复（带 usage，便于统计花费）。"""
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": cid, "type": "tool_call"}],
        usage_metadata=_USAGE,
    )


def _script_for(node: str) -> list[AIMessage]:
    """按节点给脚本：reason 先 add 再 terminate；summarize 给最终答案；其余节点给占位。"""
    if node == "reason":
        return [
            _tool_call("add", {"a": 1, "b": 2}, "c1"),
            _tool_call("terminate", {"reason": "sum computed", "outcome": "success"}, "c2"),
        ]
    if node == "summarize":
        return [AIMessage(content="1 加 2 等于 3。", usage_metadata=_USAGE)]
    return [AIMessage(content="ok", usage_metadata=_USAGE)]


class _NodeScriptFactory:
    """假模型工厂：从统计回调读出节点名，返回该节点的脚本模型，并记录 (节点, 档案)。"""

    def __init__(self) -> None:
        self.built: list[tuple[str, str]] = []

    def __call__(self, profile: str, callbacks: list[Any]) -> ScriptedChatModel:
        """每个「节点 + 档位」一个独立脚本模型。"""
        node = callbacks[0].node
        self.built.append((node, profile))
        return ScriptedChatModel(responses=_script_for(node), callbacks=callbacks)


def _settings(**update):
    """复制当前配置并覆盖字段。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


def _run(difficulty: str) -> tuple[dict, _NodeScriptFactory]:
    """用假工厂按指定难度跑一次「1+2」任务（关 checkpoint、不落事件日志）。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    out = run_manus(
        "请计算 1+2，然后结束",
        max_steps=5,
        tools=get_phase1_tools(),
        persist_event_log=False,
        use_checkpoint=False,
        difficulty=difficulty,
        route_invoker=inv,
    )
    return out, factory


# ---------- 入口决策 ----------


def test_resolve_route_off_by_default_and_model_wins() -> None:
    """开关关、未传难度 → 不路由；显式传 model → 不路由（即便传了难度）。"""
    s = _settings(llm_routing_enabled=False)
    assert _resolve_route(s, None, None, None) is None
    assert _resolve_route(s, ScriptedChatModel(responses=[]), "high", None) is None


def test_resolve_route_enabled_uses_default_tier() -> None:
    """开关开、未传难度 → 用 llm_default_tier；传 easy → low；写错报错。"""
    s = _settings(llm_routing_enabled=True, llm_default_tier="high")
    assert _resolve_route(s, None, None, None).task_tier == "high"
    assert _resolve_route(s, None, "easy", None).task_tier == "low"
    with pytest.raises(ValueError):
        _resolve_route(s, None, "super-hard", None)


def test_build_graph_requires_model_or_route() -> None:
    """既无 model 也无 route 时报错。"""
    with pytest.raises(ValueError, match="model or route"):
        build_manus_graph(None, tools=get_phase1_tools())


# ---------- 端到端（假模型） ----------


def test_routing_off_keeps_old_result_shape() -> None:
    """不开路由：行为同旧版，结果带空路由字段。"""
    model = ScriptedChatModel(
        responses=[
            _tool_call("terminate", {"reason": "done", "outcome": "success"}, "c1"),
            AIMessage(content="完成。"),
        ]
    )
    out = run_manus(
        "直接结束",
        model=model,
        max_steps=3,
        tools=get_phase1_tools(),
        persist_event_log=False,
        use_checkpoint=False,
    )
    assert out["status"] == "completed"
    assert out["route_tier"] == ""
    assert out["call_records"] == []


def test_mid_task_reason_deepseek_summarize_local() -> None:
    """mid 任务：reason 走 deepseek，summarize 走 local；结果带档位与统计。"""
    out, factory = _run("mid")
    assert out["status"] == "completed"
    assert "等于 3" in out["answer"]
    assert out["route_tier"] == "mid"
    built = dict(factory.built)
    assert built["reason"] == "deepseek"
    assert built["summarize"] == "local"
    by_node = {r["node"]: r for r in out["call_records"]}
    assert by_node["reason"]["profile"] == "deepseek"
    assert by_node["summarize"]["profile"] == "local"
    reason_calls = [r for r in out["call_records"] if r["node"] == "reason"]
    assert len(reason_calls) == 2
    assert out["call_stats"]["by_tier"]["mid"]["cost_cny"] > 0


def test_low_task_all_local_zero_cost() -> None:
    """low 任务：所有调 AI 的节点都走 local，总花费 0。"""
    out, factory = _run("easy")
    assert out["status"] == "completed"
    assert out["route_tier"] == "low"
    assert {p for _, p in factory.built} == {"local"}
    assert {r["profile"] for r in out["call_records"]} == {"local"}
    assert out["call_stats"]["total"]["cost_cny"] == 0.0


def test_route_context_cleared_after_run() -> None:
    """运行结束后路由上下文被还原，不泄漏到下一次调用。"""
    _run("mid")
    assert current_route() is None


# ---------- Explore 子 agent ----------


def test_explore_uses_low_tier_from_route_context() -> None:
    """路由上下文存在时，Explore 取 explore 节点模型（固定 low → local）。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    explore_tools.set_explore_model_override(None)
    with use_route(RouteContext(invoker=inv, task_tier="high")):
        model = explore_tools._explore_model()
    assert isinstance(model, ScriptedChatModel)
    assert factory.built == [("explore", "local")]


# ---------- DIFF-CLF T2：不传 difficulty 时自动判档位 ----------


def test_auto_diff_clf_readonly_routes_to_local() -> None:
    """不传 difficulty：只读问答题面自动判 low，全部走 local，结果带 rules 来源与理由。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    out = run_manus(
        "请只读代码回答 RETRY_LIMIT 定义在哪个文件，不要修改任何文件",
        max_steps=5,
        tools=get_phase1_tools(),
        persist_event_log=False,
        use_checkpoint=False,
        route_invoker=inv,
    )
    assert out["status"] == "completed"
    assert out["route_tier"] == "low"
    assert out["route_source"] == "rules"
    assert any("只读" in r for r in out["route_reason"])
    assert {p for _, p in factory.built} == {"local"}


def test_auto_diff_clf_multifile_feature_routes_to_mid() -> None:
    """不传 difficulty：多文件新增题面自动判 mid，reason 走 deepseek、summarize 走 local。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    out = run_manus(
        "请在 client.py 和 config.json 中新增 timeout 配置，1. 读配置；2. 设默认值；3. 写单测",
        max_steps=5,
        tools=get_phase1_tools(),
        persist_event_log=False,
        use_checkpoint=False,
        route_invoker=inv,
    )
    assert out["route_tier"] == "mid"
    assert out["route_source"] == "rules"
    assert out["route_reason"]
    built = dict(factory.built)
    assert built["reason"] == "deepseek"
    assert built["summarize"] == "local"


def test_explicit_difficulty_skips_classifier(monkeypatch) -> None:
    """显式传 difficulty 时不调用 classify_difficulty，source 为 explicit。"""
    from app import manus

    called = False

    def _boom(_prompt: str):
        nonlocal called
        called = True
        raise AssertionError("should not call classifier when difficulty is explicit")

    monkeypatch.setattr(manus, "classify_difficulty", _boom)
    out, _ = _run("high")
    assert not called
    assert out["route_tier"] == "high"
    assert out["route_source"] == "explicit"
    assert out["route_reason"] == ["显式指定:high"]

