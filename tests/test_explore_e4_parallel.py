"""SUBAGENT-EXP E4：Explore 同轮多 tool_calls 可选并行。"""

from __future__ import annotations

import threading
import time

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app.search.explore_runner import _execute_tool_calls, run_explore
from tests.test_phase1_manus_graph import ScriptedChatModel

_lock = threading.Lock()
_active = 0
_max_active = 0
_order: list[str] = []


def _reset_probe() -> None:
    """清空并行探测计数。"""
    global _active, _max_active, _order
    with _lock:
        _active = 0
        _max_active = 0
        _order = []


@tool
def semantic_search(query: str, top_k: int = 5, rebuild: bool = False) -> str:
    """带短暂 sleep 的假检索，用于观察并行重叠。"""
    global _active, _max_active
    with _lock:
        _active += 1
        _max_active = max(_max_active, _active)
        _order.append(f"start:{query}")
    time.sleep(0.15)
    with _lock:
        _active -= 1
        _order.append(f"end:{query}")
    return f"semantic_search hits=1 query={query!r} path=app/{query}.py"


@tool
def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
    """假读文件。"""
    return f"file:{path}"


def test_serial_when_parallel_false():
    """parallel=false：同轮多检索串行，峰值并发为 1。"""
    _reset_probe()
    ai = AIMessage(
        content="search two",
        tool_calls=[
            {
                "name": "semantic_search",
                "args": {"query": "a"},
                "id": "1",
                "type": "tool_call",
            },
            {
                "name": "semantic_search",
                "args": {"query": "b"},
                "id": "2",
                "type": "tool_call",
            },
        ],
    )
    tools = {semantic_search.name: semantic_search, read_file.name: read_file}
    msgs = _execute_tool_calls(ai, tools, parallel=False)
    assert len(msgs) == 2
    assert _max_active == 1
    assert msgs[0].tool_call_id == "1"
    assert msgs[1].tool_call_id == "2"


def test_parallel_when_enabled():
    """parallel=true：同轮多检索可重叠，峰值并发 > 1，顺序仍按 tool_call 原序。"""
    _reset_probe()
    ai = AIMessage(
        content="search two",
        tool_calls=[
            {
                "name": "semantic_search",
                "args": {"query": "a"},
                "id": "1",
                "type": "tool_call",
            },
            {
                "name": "semantic_search",
                "args": {"query": "b"},
                "id": "2",
                "type": "tool_call",
            },
        ],
    )
    tools = {semantic_search.name: semantic_search, read_file.name: read_file}
    msgs = _execute_tool_calls(ai, tools, parallel=True)
    assert len(msgs) == 2
    assert _max_active >= 2
    assert msgs[0].tool_call_id == "1"
    assert msgs[1].tool_call_id == "2"
    assert "query='a'" in msgs[0].content
    assert "query='b'" in msgs[1].content


def test_run_explore_parallel_flag_still_one_report():
    """parallel_search=true 时仍汇总为一份 ExploreReport。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="multi search",
                tool_calls=[
                    {
                        "name": "semantic_search",
                        "args": {"query": "hitl"},
                        "id": "c1",
                        "type": "tool_call",
                    },
                    {
                        "name": "semantic_search",
                        "args": {"query": "plan"},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="enough"),
            AIMessage(
                content=(
                    '{"summary":"涉及 hitl 与 plan",'
                    '"paths":["app/hitl.py","app/plan.py"],'
                    '"uncertainties":[],"notes":"parallel"}'
                )
            ),
        ]
    )
    report = run_explore(
        "梳理相关模块",
        model,
        tools=[semantic_search, read_file],
        max_steps=4,
        parallel_search=True,
    )
    assert report.summary
    assert len(report.paths) >= 1
