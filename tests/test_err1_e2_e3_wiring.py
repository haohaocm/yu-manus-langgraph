"""ERR-1 E2/E3：失败摘要写入语义 + reason 拼块。"""

from __future__ import annotations

from langchain_core.messages import ToolMessage

from app.evaluation.tool_failure_feedback import (
    build_tool_failure_records,
    format_tool_failed_block,
)


def test_e2_round_covers_failures_and_clears_when_ok():
    """本轮有失败 → 有 records；本轮全 ok → 空列表（覆盖语义）。"""
    failed = [
        ToolMessage(
            content="error: path is empty",
            tool_call_id="1",
            name="read_file",
        )
    ]
    ok = [
        ToolMessage(content="ok\ndata", tool_call_id="2", name="read_file"),
    ]
    assert build_tool_failure_records(failed)
    assert build_tool_failure_records(ok) == []


def test_e3_block_for_reason_next_prompt():
    """E3：state 中的 last_tool_errors 可收成 [tool_failed] 拼进 next_prompt。"""
    records = build_tool_failure_records(
        [
            ToolMessage(
                content="error: working_directory does not exist: x",
                tool_call_id="1",
                name="run_shell",
            )
        ]
    )
    # 模拟 tools 写入 state 后 reason 读取
    state = {"last_tool_errors": records}
    block = format_tool_failed_block(list(state.get("last_tool_errors") or []))
    assert block.startswith("[tool_failed]")
    assert "run_shell" in block
    chunks = [c for c in ("plan…", block, "NEXT") if c]
    assert any("[tool_failed]" in c for c in chunks)
