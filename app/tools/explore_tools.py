"""主 Agent 工具：explore_codebase（派只读 Explore 小 Agent，返回摘要）。"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import tool

from app.config import get_settings
from app.llm import build_chat_model
from app.routing.context import current_route
from app.search.explore_report import ExploreReport
from app.search.explore_route import route_search
from app.search.explore_runner import run_explore

# 单测可注入假模型，避免打真 LLM
_explore_model_override: BaseChatModel | None = None
_last_explore_report: ExploreReport | None = None


def set_explore_model_override(model: BaseChatModel | None) -> None:
    """测试用：覆盖 Explore 使用的聊天模型；传 None 恢复默认。"""
    global _explore_model_override
    _explore_model_override = model


def _explore_model() -> BaseChatModel:
    """
    选 Explore 子 agent 的模型：测试覆盖 > 本次运行的路由上下文（``explore`` 固定 low 档，带统计）
    > 默认 ``build_chat_model()``（未开路由的旧行为）。
    """
    if _explore_model_override is not None:
        return _explore_model_override
    route = current_route()
    if route is not None:
        return route.model_for("explore")
    return build_chat_model()


def get_last_explore_report() -> ExploreReport | None:
    """取出最近一次 explore_codebase 产生的报告（供 tools 节点写 state）。"""
    return _last_explore_report


def clear_last_explore_report() -> None:
    """清空最近报告缓存。"""
    global _last_explore_report
    _last_explore_report = None


def format_explore_tool_result(report: ExploreReport) -> str:
    """把 ExploreReport 收成 ToolMessage 可读文本（含 JSON 块便于解析）。"""
    payload = report.to_dict()
    paths = ", ".join(report.paths[:12]) if report.paths else "(none)"
    unc = "; ".join(report.uncertainties[:8]) if report.uncertainties else "(none)"
    return (
        "explore_codebase ok\n"
        f"summary: {report.summary}\n"
        f"paths: {paths}\n"
        f"uncertainties: {unc}\n"
        f"EXPLORE_REPORT_JSON:{json.dumps(payload, ensure_ascii=False)}"
    )


def parse_explore_report_from_tool_content(content: str) -> dict[str, Any] | None:
    """从工具返回串解析 EXPLORE_REPORT_JSON。"""
    text = content or ""
    marker = "EXPLORE_REPORT_JSON:"
    idx = text.find(marker)
    if idx < 0:
        return None
    raw = text[idx + len(marker) :].strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


@tool
def explore_codebase(goal: str) -> str:
    """
    Broad read-only exploration of the workspace codebase.

    Use when the task needs multi-hop search across many files (architecture,
    call chains, "find all usages", whole-module梳理). Do NOT use for a single
    known path — prefer grep / semantic_search / read_file instead.
    Returns a short summary + key paths for the main agent.
    """
    global _last_explore_report
    g = (goal or "").strip()
    if not g:
        _last_explore_report = ExploreReport.empty(notes="empty_goal")
        return format_explore_tool_result(_last_explore_report)

    model = _explore_model()
    settings = get_settings()
    verdict = route_search(g, model=model, settings=settings)
    if verdict.kind == "small":
        # 路由认为小范围：不跑 Explore，提示主 Agent 改用轻量检索
        _last_explore_report = ExploreReport(
            summary=(
                "路由判定为小范围检索，未启动 Explore。"
                f"请改用 semantic_search / grep / read_file。原因：{verdict.reason}"
            ),
            paths=[],
            uncertainties=[],
            notes=f"routed_small source={verdict.source} conf={verdict.confidence}",
        )
        return (
            "explore_codebase skipped: route=small\n"
            f"source={verdict.source} confidence={verdict.confidence} "
            f"reason={verdict.reason}\n"
            "hint: use semantic_search, grep, or read_file instead\n"
            f"EXPLORE_REPORT_JSON:"
            f"{json.dumps(_last_explore_report.to_dict(), ensure_ascii=False)}"
        )

    report = run_explore(g, model)
    # 在 notes 中留下路由痕迹，便于日志
    if not report.notes:
        report.notes = (
            f"routed_explore source={verdict.source} conf={verdict.confidence}"
        )
    else:
        report.notes = (
            f"{report.notes}; routed_explore "
            f"source={verdict.source} conf={verdict.confidence}"
        )
    _last_explore_report = report
    return format_explore_tool_result(report)
