"""ERR-1 E1：工具失败摘要纯函数。"""

from __future__ import annotations

from langchain_core.messages import HumanMessage, ToolMessage

from app.evaluation.tool_failure_feedback import (
    build_tool_failure_record,
    build_tool_failure_records,
    format_tool_failed_block,
    truncate_failure_text,
)


def test_ok_result_returns_none():
    """成功正文不进失败记录。"""
    assert build_tool_failure_record(tool="read_file", content="ok\nhello") is None


def test_logic_error_record_has_summary_and_hint():
    """error: 逻辑失败 → logic + summary + hint。"""
    rec = build_tool_failure_record(
        tool="run_shell",
        content="error: working_directory does not exist: foo\nexit_code=1",
    )
    assert rec is not None
    assert rec["tool"] == "run_shell"
    assert rec["error_class"] == "logic"
    assert "error:" in rec["summary"]
    assert rec["hint"]


def test_transient_classified():
    """超时类归 transient，仍出摘要（E1 不负责重试）。"""
    rec = build_tool_failure_record(
        tool="run_shell",
        content="error: Read timed out while waiting",
    )
    assert rec is not None
    assert rec["error_class"] == "transient"


def test_truncate_keeps_head_and_tail():
    """超长正文截断且含省略标记。"""
    body = "A" * 300 + "MID" + "B" * 300
    out = truncate_failure_text(body, head=20, tail=20)
    assert "truncated" in out
    assert out.startswith("A" * 20)
    assert out.endswith("B" * 20)


def test_build_records_skips_non_tools_and_ok():
    """只收集失败 ToolMessage。"""
    msgs = [
        HumanMessage(content="go"),
        ToolMessage(content="ok\nfile", tool_call_id="1", name="read_file"),
        ToolMessage(
            content="error: path is empty",
            tool_call_id="2",
            name="read_file",
        ),
    ]
    rows = build_tool_failure_records(msgs)
    assert len(rows) == 1
    assert rows[0]["tool"] == "read_file"


def test_format_tool_failed_block():
    """格式化为 reason 用块；空列表空串。"""
    assert format_tool_failed_block([]) == ""
    block = format_tool_failed_block(
        [
            {
                "tool": "semantic_search",
                "error_class": "logic",
                "summary": "semantic_search: error: empty query",
                "hint": "Fix search query",
            }
        ]
    )
    assert block.startswith("[tool_failed]")
    assert "tool=semantic_search" in block
    assert "summary=" in block
    assert "hint=" in block
