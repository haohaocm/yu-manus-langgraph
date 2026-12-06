"""SUBAGENT-EXP E2：explore_codebase 注册、HITL 只读、tools 写 state、SSE。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.config import Settings, get_settings
from app.hitl.policy import HitlDecision, classify_tool_call
from app.manus import _summarize_node_update
from app.search.explore_report import ExploreReport
from app.tools.explore_tools import (
    clear_last_explore_report,
    format_explore_tool_result,
    parse_explore_report_from_tool_content,
    set_explore_model_override,
)
from app.tools.loader import load_agent_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_explore_in_loader_and_readonly_hitl(monkeypatch):
    """工具已注册；HITL 对 explore_codebase 为 allow_auto。"""
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("MCP_ENABLED", "false")
    get_settings.cache_clear()
    names = {
        t.name
        for t in load_agent_tools(Settings(hitl_enabled=True, mcp_enabled=False))
    }
    assert "explore_codebase" in names
    v = classify_tool_call("explore_codebase", {"goal": "梳理全项目 HITL"})
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_parse_and_format_report_roundtrip():
    """报告格式化与解析。"""
    r = ExploreReport(
        summary="找到鉴权入口",
        paths=["app/demo/auth.py"],
        uncertainties=[],
        notes="t",
    )
    text = format_explore_tool_result(r)
    obj = parse_explore_report_from_tool_content(text)
    assert obj is not None
    assert obj["summary"] == "找到鉴权入口"
    assert "app/demo/auth.py" in obj["paths"]


def test_tools_node_explore_state_patch_logic():
    """模拟 tools 节点：从 ToolMessage 解析并得到 state 补丁字段。"""
    from langchain_core.messages import ToolMessage

    content = format_explore_tool_result(
        ExploreReport(
            summary="HITL 在 hitl 包",
            paths=["app/hitl/policy.py"],
            uncertainties=[],
            notes="",
        )
    )
    msg = ToolMessage(content=content, name="explore_codebase", tool_call_id="e1")
    report_dict = parse_explore_report_from_tool_content(str(msg.content))
    assert report_dict is not None
    assert "HITL" in str(report_dict.get("summary") or "")
    assert "app/hitl/policy.py" in (report_dict.get("paths") or [])


def test_explore_codebase_tool_with_fake_model():
    """真实工具 + 假模型跑通 run_explore。"""
    clear_last_explore_report()
    set_explore_model_override(
        ScriptedChatModel(
            responses=[
                AIMessage(content="enough"),
                AIMessage(
                    content=(
                        '{"summary":"登录在 auth",'
                        '"paths":["app/demo/auth.py"],'
                        '"uncertainties":[],"notes":""}'
                    )
                ),
            ]
        )
    )
    from app.tools.explore_tools import explore_codebase

    text = explore_codebase.invoke({"goal": "摸清登录"})
    set_explore_model_override(None)
    assert "explore_codebase ok" in text
    assert "EXPLORE_REPORT_JSON:" in text


def test_manus_sse_includes_explore_fields():
    """SSE 投影含 explore_summary / paths。"""
    out = _summarize_node_update(
        "tools",
        {
            "explore_last_report": {
                "summary": "鉴权在 auth 模块",
                "paths": ["app/a.py", "app/b.py"],
                "uncertainties": ["是否还有旧入口"],
            },
            "step_logs": ["x"],
        },
    )
    assert out.get("explore_summary")
    assert out.get("explore_paths")
    assert out.get("explore_uncertainties")
