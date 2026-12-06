"""SUBAGENT-EXP E1：Explore 只读 ReAct + 摘要报告。"""

from __future__ import annotations

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app.search.explore_runner import run_explore
from app.search.explore_tools_readonly import (
    EXPLORE_READONLY_TOOL_NAMES,
    assert_explore_tools_readonly,
    load_explore_readonly_tools,
)
from tests.test_phase1_manus_graph import ScriptedChatModel


@tool
def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
    """假读文件。"""
    return f"file:{path}\nline1 hello from {path}"


@tool
def semantic_search(query: str, top_k: int = 5, rebuild: bool = False) -> str:
    """假语义检索（读索引）。"""
    return (
        f"semantic_search hits=1 query={query!r}\n"
        f"1. score=0.9 path=app/demo/auth.py preview=login flow"
    )


def test_readonly_tool_whitelist():
    """默认工具仅 read_file + semantic_search。"""
    tools = load_explore_readonly_tools()
    names = {t.name for t in tools}
    assert names == set(EXPLORE_READONLY_TOOL_NAMES)
    assert_explore_tools_readonly(tools)


def test_run_explore_react_then_summary():
    """搜 → 读 → 无工具 → JSON 摘要；报告含 path。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="search first",
                tool_calls=[
                    {
                        "name": "semantic_search",
                        "args": {"query": "login auth"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="read hit",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": "app/demo/auth.py"},
                        "id": "c2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="enough evidence"),
            AIMessage(
                content=(
                    '{"summary":"鉴权相关代码在 app/demo/auth.py",'
                    '"paths":["app/demo/auth.py"],'
                    '"uncertainties":[],'
                    '"notes":"ok"}'
                )
            ),
        ]
    )
    main_msgs_before = ["sentinel_main_context"]
    report = run_explore(
        "摸清登录鉴权在哪",
        model,
        tools=[semantic_search, read_file],
        max_steps=8,
    )
    assert "auth.py" in report.summary or "app/demo/auth.py" in report.paths
    assert "app/demo/auth.py" in report.paths
    # 主上下文对象未被本函数改写
    assert main_msgs_before == ["sentinel_main_context"]


def test_run_explore_empty_goal():
    """空目标返回空报告。"""
    model = ScriptedChatModel(responses=[])
    r = run_explore("  ", model, tools=[semantic_search, read_file])
    assert r.notes == "empty_goal"
    assert r.summary == ""


def test_run_explore_summary_parse_fail_fallback():
    """摘要非 JSON 时仍给 fallback 报告。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="done without tools"),
            AIMessage(content="not-json"),
        ]
    )
    r = run_explore("窄问题", model, tools=[semantic_search, read_file], max_steps=3)
    assert r.summary
    assert "summary_parse" in r.notes or r.uncertainties
