"""WS-PATH-FIX：workspace_info 工具 + reason 注入一行 abs 事实。"""

from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings, get_settings
from app.graph.nodes import make_reason_node
from app.prompts import is_reason_control_human
from app.tools.fs_tools import (
    format_workspace_fact_line,
    format_workspace_info,
    workspace_info,
)
from app.tools.loader import load_agent_tools
from app.tools.local_tools import terminate
from app.tools.path_sandbox import get_workspace_root, project_root
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_format_workspace_info_tmp_absolute(tmp_path: Path):
    """临时 Settings 指向 tmp 时，摘要含该绝对路径与配置原文。"""
    s = Settings(workspace_root=str(tmp_path))
    text = format_workspace_info(settings=s)
    abs_root = get_workspace_root(s)
    assert f"workspace_root_abs={abs_root}" in text
    assert str(tmp_path.resolve()) in text
    assert f"workspace_root_config={tmp_path}" in text or str(tmp_path) in text
    assert f"project_root={project_root()}" in text
    assert "error:" not in text


def test_workspace_info_tool_invoke(tmp_path: Path, monkeypatch):
    """@tool 无参调用与 format 一致（经 Settings 覆盖）。"""
    s = Settings(workspace_root=str(tmp_path))
    monkeypatch.setattr("app.tools.fs_tools.get_settings", lambda: s)
    out = workspace_info.invoke({})
    assert f"workspace_root_abs={tmp_path.resolve()}" in out


def test_loader_includes_workspace_info():
    """Agent 工具列表含 workspace_info。"""
    names = {t.name for t in load_agent_tools(Settings(mcp_enabled=False))}
    assert "workspace_info" in names


def test_format_workspace_fact_line(tmp_path: Path):
    """W3：一行事实含当前 abs，与 get_workspace_root 一致。"""
    s = Settings(workspace_root=str(tmp_path))
    line = format_workspace_fact_line(settings=s)
    assert line == f"[workspace] abs={get_workspace_root(s)}"
    assert str(tmp_path.resolve()) in line


def test_is_reason_control_human_skips_workspace_block():
    """注入块不应被当成用户问题。"""
    assert is_reason_control_human("[workspace] abs=C:/demo/ws")
    assert is_reason_control_human(
        "[workspace] abs=C:/demo/ws\n\nBased on user needs, proactively select"
    )
    assert not is_reason_control_human("工作目录绝对路径是什么")


class _CaptureScriptedModel(ScriptedChatModel):
    """ScriptedChatModel + 记录 reason 的 invoke 消息。"""

    last_messages: list = []

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        type(self).last_messages = list(messages)
        return super()._generate(messages, stop=stop, **kwargs)


def test_reason_injects_workspace_fact_line(tmp_path: Path, monkeypatch):
    """W3：reason 拼装的末尾 HumanMessage 含 [workspace] abs= 当前根。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    get_settings.cache_clear()
    try:
        _CaptureScriptedModel.last_messages = []
        model = _CaptureScriptedModel(responses=[AIMessage(content="path answered")])
        reason = make_reason_node(model, [terminate])
        state = {
            "messages": [HumanMessage(content="工作目录绝对路径是什么")],
            "step": 0,
            "max_steps": 5,
            "step_logs": [],
            "plan": [],
            "plan_skipped": True,
            "plan_step_index": 0,
            "rolling_summary": "",
            "summary_through_turn": -1,
            "summary_pending_rules": "",
            "summary_pending_turn_count": 0,
        }
        out = reason(state)
        assert out.get("status") in {"completed", "finished", "running"}
        abs_root = str(tmp_path.resolve())
        human_tails = [
            str(m.content)
            for m in _CaptureScriptedModel.last_messages
            if isinstance(m, HumanMessage)
        ]
        assert any(f"[workspace] abs={abs_root}" in h for h in human_tails)
    finally:
        get_settings.cache_clear()
