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
from app.tools.loader import load_agent_tools


def build_manus_graph(
    model: BaseChatModel,
    tools: list | None = None,
    *,
    checkpointer: Any | None = None,
):
    """
    构建 Plan（可选）+ ReAct + 重规划 + 总结 + 结束落盘 图：

        START → query_rewrite → plan_clf → (plan →)? reason ⇄ tools
              tools 失败且可重规划 → replan → reason
              终态 → verify_task → summarize → persist_run → END
              verify 失败 → reason
    """
    tool_list = tools if tools is not None else load_agent_tools()
    graph = StateGraph(ManusState)
    graph.add_node("query_rewrite", make_query_rewrite_node(model))
    graph.add_node("plan_clf", make_plan_clf_node(model))
    graph.add_node("plan", make_plan_node(model))
    graph.add_node("replan", make_replan_node(model))
    graph.add_node("reason", make_reason_node(model, tool_list))
    graph.add_node("tools", make_tools_node(tool_list, model))
    graph.add_node("verify_task", make_verify_task_node())
    graph.add_node("summarize", make_summarize_node(model))
    graph.add_node("persist_run", make_persist_run_node(model))

    graph.add_edge(START, "query_rewrite")
    graph.add_edge("query_rewrite", "plan_clf")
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
