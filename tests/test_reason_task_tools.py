"""REASON-TASK T2：按类型过滤 bind_tools，越权调用回喂错误。"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import SimpleChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings, get_settings
from app.graph.nodes import make_reason_node, make_tools_node
from app.reason_task.tools import (
    allowed_tool_names_for_type,
    filter_tools_for_task_type,
    is_tool_allowed,
)
from app.tools.loader import load_agent_tools
from app.tools.local_tools import terminate


class _BindCaptureModel(SimpleChatModel):
    """假模型：记下 bind_tools 拿到的工具名，并返回固定回复。"""

    last_tool_names: list[str] = []

    def __init__(self, responses: list[AIMessage], **kwargs: Any):
        super().__init__(**kwargs)
        object.__setattr__(self, "_responses", list(responses))

    @property
    def _llm_type(self) -> str:
        return "bind-capture"

    def _call(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> str:
        return str(self._responses[0].content if self._responses else "")

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        msg = self._responses.pop(0) if self._responses else AIMessage(content="ok")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: list, **kwargs: Any):
        type(self).last_tool_names = [
            str(getattr(t, "name", "") or "") for t in tools
        ]
        return self


def _reason_state(task_type: str) -> dict:
    return {
        "messages": [HumanMessage(content="请解释 checkpoint")],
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
        "task_type": task_type,
        "query_rewrite_text": "请解释 checkpoint",
    }


def _offline_tools(monkeypatch) -> list:
    """关 MCP / HITL，加载完整本地工具列表。"""
    monkeypatch.setenv("MCP_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("REASON_TASK_TOOL_FILTER_ENABLED", "true")
    get_settings.cache_clear()
    return load_agent_tools(get_settings())


def test_qa_explore_allowlist_excludes_writes():
    """qa / explore 白名单不含写盘、shell、MCP 调用。"""
    for kind in ("qa", "explore"):
        allow = allowed_tool_names_for_type(kind)
        assert allow is not None
        assert "write_file" not in allow
        assert "str_replace" not in allow
        assert "run_shell" not in allow
        assert "mcp_call" not in allow
        assert "read_file" in allow
        assert "terminate" in allow


def test_edit_general_unrestricted():
    """edit / general 不收紧（None）。"""
    assert allowed_tool_names_for_type("edit") is None
    assert allowed_tool_names_for_type("general") is None


def test_filter_qa_drops_write_keeps_read(monkeypatch):
    """过滤后 qa 无写盘，仍有读文件与 terminate。"""
    tools = _offline_tools(monkeypatch)
    try:
        names = [
            getattr(t, "name", "")
            for t in filter_tools_for_task_type(tools, "qa")
        ]
        assert "write_file" not in names
        assert "str_replace" not in names
        assert "run_shell" not in names
        assert "read_file" in names
        assert "list_dir" in names
        assert "terminate" in names
    finally:
        get_settings.cache_clear()


def test_filter_edit_keeps_write(monkeypatch):
    """edit 过滤后仍含写盘。"""
    tools = _offline_tools(monkeypatch)
    try:
        names = [
            getattr(t, "name", "")
            for t in filter_tools_for_task_type(tools, "edit")
        ]
        assert "write_file" in names
        assert "str_replace" in names
        assert "run_shell" in names
    finally:
        get_settings.cache_clear()


def test_filter_switch_off_keeps_all(monkeypatch):
    """开关关闭时 qa 仍拿到全量工具。"""
    tools = _offline_tools(monkeypatch)
    try:
        s = Settings(reason_task_tool_filter_enabled=False)
        names = [
            getattr(t, "name", "")
            for t in filter_tools_for_task_type(tools, "qa", settings=s)
        ]
        assert "write_file" in names
        assert is_tool_allowed("write_file", "qa", settings=s)
    finally:
        get_settings.cache_clear()


def test_reason_bind_tools_qa_without_write(monkeypatch):
    """reason 对 qa 绑定的工具不含 write_file。"""
    tools = _offline_tools(monkeypatch)
    try:
        _BindCaptureModel.last_tool_names = []
        model = _BindCaptureModel(responses=[AIMessage(content="ok")])
        reason = make_reason_node(model, tools)
        reason(_reason_state("qa"))
        names = list(_BindCaptureModel.last_tool_names)
        assert "write_file" not in names
        assert "str_replace" not in names
        assert "read_file" in names
        assert "terminate" in names
    finally:
        get_settings.cache_clear()


def test_reason_bind_tools_edit_with_write(monkeypatch):
    """reason 对 edit 绑定的工具含 write_file。"""
    tools = _offline_tools(monkeypatch)
    try:
        _BindCaptureModel.last_tool_names = []
        model = _BindCaptureModel(responses=[AIMessage(content="ok")])
        reason = make_reason_node(model, tools)
        reason(_reason_state("edit"))
        names = list(_BindCaptureModel.last_tool_names)
        assert "write_file" in names
        assert "read_file" in names
    finally:
        get_settings.cache_clear()


def test_tools_node_blocks_qa_write(tmp_path, monkeypatch):
    """qa 越权 write_file：不落盘，回喂 error。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CRED_SCORE_ENABLED", "false")
    monkeypatch.setenv("TOOL_FAILURE_FEEDBACK_ENABLED", "false")
    monkeypatch.setenv("REASON_TASK_TOOL_FILTER_ENABLED", "true")
    get_settings.cache_clear()
    try:
        from app.tools.fs_write import write_file

        node = make_tools_node([write_file, terminate])
        ai = AIMessage(
            content="write",
            tool_calls=[
                {
                    "name": "write_file",
                    "args": {"path": "qa.txt", "content": "nope"},
                    "id": "w1",
                    "type": "tool_call",
                }
            ],
        )
        out = node(
            {
                "messages": [ai],
                "step": 1,
                "step_logs": [],
                "status": "running",
                "plan": [],
                "plan_step_index": 0,
                "task_type": "qa",
            }
        )
        msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
        assert len(msgs) == 1
        assert str(msgs[0].content).startswith("error:")
        assert "not allowed" in str(msgs[0].content)
        assert not (tmp_path / "qa.txt").exists()
        assert any("reason_task_tool_blocked" in x for x in out.get("step_logs") or [])
    finally:
        get_settings.cache_clear()


def test_tools_node_allows_edit_write(tmp_path, monkeypatch):
    """edit 允许 write_file 真正执行。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CRED_SCORE_ENABLED", "false")
    monkeypatch.setenv("TOOL_FAILURE_FEEDBACK_ENABLED", "false")
    monkeypatch.setenv("REASON_TASK_TOOL_FILTER_ENABLED", "true")
    get_settings.cache_clear()
    try:
        from app.tools.fs_write import write_file

        node = make_tools_node([write_file, terminate])
        ai = AIMessage(
            content="write",
            tool_calls=[
                {
                    "name": "write_file",
                    "args": {"path": "edit.txt", "content": "ok"},
                    "id": "w1",
                    "type": "tool_call",
                }
            ],
        )
        out = node(
            {
                "messages": [ai],
                "step": 1,
                "step_logs": [],
                "status": "running",
                "plan": [],
                "plan_step_index": 0,
                "task_type": "edit",
            }
        )
        msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
        assert len(msgs) == 1
        assert str(msgs[0].content).startswith("ok")
        assert (tmp_path / "edit.txt").read_text(encoding="utf-8") == "ok"
    finally:
        get_settings.cache_clear()
