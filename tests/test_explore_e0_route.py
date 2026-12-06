"""SUBAGENT-EXP E0：大/小查询路由规则与报告骨架。"""

from __future__ import annotations

from app.search.explore_report import ExploreReport
from app.search.explore_route import route_search


def test_explore_report_empty_and_to_dict():
    """空报告可序列化。"""
    r = ExploreReport.empty(notes="e0")
    d = r.to_dict()
    assert d["summary"] == ""
    assert d["paths"] == []
    assert d["notes"] == "e0"


def test_small_known_file():
    """点名文件 → small。"""
    v = route_search("读一下 app/search/hybrid.py 里 search_hybrid 怎么写的")
    assert v.kind == "small"
    assert "file_path" in v.signals or "symbol" in v.signals


def test_small_symbol_service():
    """点名服务类 → small。"""
    v = route_search("UserService 的 validateToken 返回什么")
    assert v.kind == "small"


def test_small_semantic_tool_hint():
    """明确只要 semantic_search → small。"""
    v = route_search("用 semantic_search 查一下 embedding 超时配置 top_k=5")
    assert v.kind == "small"


def test_explore_whole_repo():
    """全仓梳理 → explore。"""
    v = route_search("梳理整个仓库里 HITL 是怎么串起来的")
    assert v.kind == "explore"
    assert "explore_strong" in v.signals


def test_explore_find_all_usages():
    """找出所有引用 → explore。"""
    v = route_search("找出所有调用 write_file 的地方")
    assert v.kind == "explore"


def test_explore_soft_where_used():
    """哪里在用 → explore。"""
    v = route_search("plan_clf 在哪些地方被用到，相关的文件有哪些")
    assert v.kind == "explore"
    assert "explore_soft" in v.signals or "explore_strong" in v.signals


def test_explore_beats_path_when_strong():
    """强 explore 信号优先于顺带文件名。"""
    v = route_search("在全项目里摸清鉴权链路，包括 AuthFilter.java 附近")
    assert v.kind == "explore"


def test_default_narrow_question_small():
    """窄问题无锚点也默认 small。"""
    v = route_search("hybrid_alpha 默认值是多少")
    assert v.kind == "small"
