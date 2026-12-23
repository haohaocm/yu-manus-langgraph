"""组装并编译 Manus 状态图。"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from app.graph.nodes import (
    make_persist_run_node,
    make_plan_clf_node,
    make_plan_node,
    make_query_rewrite_node,
    make_task_clf_node,
    make_reason_node,
    make_replan_node,
    make_summarize_node,
    make_tools_node,
    make_verify_task_node,
    route_after_plan_clf,
    route_after_reason,
    route_after_tools,
    route_after_verify_task,
)
from app.graph.state import ManusState
from app.routing.context import RouteContext
from app.tools.loader import load_agent_tools


def build_manus_graph(
    model: BaseChatModel | None,
    tools: list | None = None,
    *,
    checkpointer: Any | None = None,
    route: RouteContext | None = None,
):
    """
    构建 Plan（可选）+ ReAct + 重规划 + 总结 + 结束落盘 图：

        START → query_rewrite → task_clf → plan_clf → (plan →)? reason ⇄ tools
              tools 失败且可重规划 → replan → reason
              终态 → verify_task → summarize → persist_run → END
              verify 失败 → reason

    MULTI-AGENT-ROUTE：传 ``route`` 时各节点按「节点档位表 + 本次任务档位」取各自模型
    （``model`` 可为 None）；不传时所有节点共用 ``model``（旧行为）。
    """
    if route is None and model is None:
        raise ValueError("build_manus_graph requires model or route")

    def m(node: str) -> BaseChatModel:
        """取某节点使用的模型：开路由走档位表，否则统一用 ``model``。"""
        return route.model_for(node) if route is not None else model  # type: ignore[return-value]

    def low_model(node: str) -> BaseChatModel:
        """固定低档（本地）的辅助节点模型：开路由按档位表取该节点模型，否则直接建低档模型。"""
        if route is not None:
            return route.model_for(node)
        from app.llm import build_chat_model
        from app.routing.tiers import tier_to_profile

        return build_chat_model(profile=tier_to_profile("low"))

    def profile_of(node: str) -> str | None:
        """CTX-8K-DYN：节点实际所用模型档案名（开路由按档位表；否则 None，节点内退回 llm_profile）。"""
        if route is None:
            return None
        try:
            return route.invoker.route(route.task_tier, node)[1]
        except Exception:  # noqa: BLE001 — 假调用器等取不到档案时，预算退回 llm_profile
            return None

    tool_list = tools if tools is not None else load_agent_tools()
    graph = StateGraph(ManusState)
    graph.add_node("query_rewrite", make_query_rewrite_node(m("query_rewrite")))
    graph.add_node("task_clf", make_task_clf_node(model_factory=lambda: low_model("task_clf")))
    graph.add_node("plan_clf", make_plan_clf_node(m("plan_clf")))
    graph.add_node("plan", make_plan_node(m("plan")))
    graph.add_node("replan", make_replan_node(m("replan")))
    graph.add_node(
        "reason", make_reason_node(m("reason"), tool_list, profile_name=profile_of("reason"))
    )
    graph.add_node("tools", make_tools_node(tool_list, m("tools")))
    graph.add_node("verify_task", make_verify_task_node(judge_model_factory=lambda: low_model("completion_judge")))
    graph.add_node(
        "summarize", make_summarize_node(m("summarize"), profile_name=profile_of("summarize"))
    )
    graph.add_node("persist_run", make_persist_run_node(m("persist_run")))

    graph.add_edge(START, "query_rewrite")
    graph.add_edge("query_rewrite", "task_clf")
    graph.add_edge("task_clf", "plan_clf")
    graph.add_conditional_edges(
        "plan_clf",
        route_after_plan_clf,
        {"plan": "plan", "reason": "reason"},
    )
    graph.add_edge("plan", "reason")
    graph.add_conditional_edges(
        "reason",
        route_after_reason,
        {
            "tools": "tools",
            "verify_task": "verify_task",
            "persist_run": "persist_run",
        },
    )
    graph.add_conditional_edges(
        "tools",
        route_after_tools,
        {
            "replan": "replan",
            "reason": "reason",
            "verify_task": "verify_task",
            "persist_run": "persist_run",
        },
    )
    graph.add_conditional_edges(
        "verify_task",
        route_after_verify_task,
        {
            "summarize": "summarize",
            "reason": "reason",
            "persist_run": "persist_run",
        },
    )
    graph.add_edge("replan", "reason")
    graph.add_edge("summarize", "persist_run")
    graph.add_edge("persist_run", END)
    return graph.compile(checkpointer=checkpointer)
