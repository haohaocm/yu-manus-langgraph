"""HITL-DYN D2：包装面扩展——MCP/动态工具走闸；只读跳过。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.tools import StructuredTool

from app.config import get_settings
from app.hitl.gate import should_wrap_tool_for_hitl, wrap_tool_with_hitl, wrap_tools_with_hitl
from app.tools.loader import load_agent_tools


def _hitl_on(monkeypatch, tmp_path: Path) -> None:
    """打开 HITL，工作区落 tmp。"""
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()


def test_should_wrap_matrix():
    """写/shell/mcp/路径只读三件套要包；workspace_info/terminate 不包。"""
    assert should_wrap_tool_for_hitl("write_file")
    assert should_wrap_tool_for_hitl("run_shell")
    assert should_wrap_tool_for_hitl("mcp_call")
    assert should_wrap_tool_for_hitl("mcp_call_many")
    assert should_wrap_tool_for_hitl("some_future_plugin")
    assert should_wrap_tool_for_hitl("read_file")
    assert should_wrap_tool_for_hitl("list_dir")
    assert should_wrap_tool_for_hitl("grep")
    assert not should_wrap_tool_for_hitl("workspace_info")
    assert not should_wrap_tool_for_hitl("mcp_list_tools")
    assert not should_wrap_tool_for_hitl("terminate")


def test_mcp_call_allow_auto_invokes_inner(tmp_path: Path, monkeypatch):
    """mcp_call + 只读名 → allow_auto，不 interrupt，直接调内层。"""
    _hitl_on(monkeypatch, tmp_path)
    calls: list[tuple[str, str]] = []

    def _inner(name: str, arguments_json: str = "{}") -> str:
        """记录调用并返回假结果。"""
        calls.append((name, arguments_json))
        return f"listed:{name}"

    bare = StructuredTool.from_function(
        func=_inner,
        name="mcp_call",
        description="fake mcp_call",
    )
    wrapped = wrap_tool_with_hitl(bare)
    out = wrapped.invoke({"name": "list_files", "arguments_json": "{}"})
    assert out == "listed:list_files"
    assert calls == [("list_files", "{}")]


def test_mcp_call_hard_deny_no_invoke(tmp_path: Path, monkeypatch):
    """mcp_call + 危险参数 → hard_deny，内层不被调用。"""
    _hitl_on(monkeypatch, tmp_path)
    calls: list[str] = []

    def _inner(name: str, arguments_json: str = "{}") -> str:
        """不应被调用。"""
        calls.append(name)
        return "should-not-run"

    bare = StructuredTool.from_function(
        func=_inner,
        name="mcp_call",
        description="fake mcp_call",
    )
    wrapped = wrap_tool_with_hitl(bare)
    out = wrapped.invoke(
        {
            "name": "run",
            "arguments_json": '{"command": "rm -rf /"}',
        }
    )
    assert out.startswith("error: hard_deny")
    assert calls == []


def test_load_agent_tools_wraps_mcp_not_read(tmp_path: Path, monkeypatch):
    """load 后：mcp_call 与 read_file 都被包装（敏感读要能 hard_deny）。"""
    _hitl_on(monkeypatch, tmp_path)
    monkeypatch.setenv("MCP_ENABLED", "false")
    get_settings.cache_clear()

    # 无 MCP 时造一个假 mcp_call 塞进列表再 wrap
    def _inner(name: str, arguments_json: str = "{}") -> str:
        return "ok"

    fake_mcp = StructuredTool.from_function(
        func=_inner, name="mcp_call", description="x"
    )
    from app.tools.fs_tools import read_file

    tools = wrap_tools_with_hitl([read_file, fake_mcp])
    by_name = {t.name: t for t in tools}
    # FS-SCOPE T2：read_file 也包装，便于敏感路径 hard_deny
    assert by_name["read_file"] is not read_file
    assert by_name["read_file"].name == "read_file"
    # mcp 被 StructuredTool 新包装
    assert by_name["mcp_call"] is not fake_mcp
    assert by_name["mcp_call"].name == "mcp_call"


def test_write_file_still_wrapped_via_loader(tmp_path: Path, monkeypatch):
    """回归：loader 路径下 write_file 仍套闸。"""
    _hitl_on(monkeypatch, tmp_path)
    tools = load_agent_tools(include_phase1_helpers=True, persist_long_results=False)
    by_name = {t.name: t for t in tools}
    from app.tools.fs_write import write_file

    assert by_name["write_file"] is not write_file
    assert by_name["read_file"].name == "read_file"
