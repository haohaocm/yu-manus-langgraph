"""CTX-1 阶段 B：Pointer 地址簿。"""

from langchain_core.messages import AIMessage, ToolMessage

from app.context.pointers import Pointer, build_pointers, format_pointers_block
from app.context.window import Turn, segment_turns


def _persisted_tool_text(path: str) -> str:
    return (
        "[tool_result_persisted]\n"
        "tool=echo\n"
        "chars=9999\n"
        f"path={path}\n"
        "preview:\n"
        "hello\n"
        "hint: use read_file on path for full content"
    )


def test_build_pointers_extracts_ce3_path():
    """older 含 CE-3 落盘文案时，Pointer 带 tool_output path。"""
    turns = segment_turns(
        [
            AIMessage(
                content="call",
                tool_calls=[{"id": "1", "name": "echo", "args": {}}],
            ),
            ToolMessage(
                content=_persisted_tool_text("artifacts/tool_outputs/big.txt"),
                tool_call_id="1",
                name="echo",
            ),
            AIMessage(content="later"),
        ]
    )
    # 把第一回合当 older
    older = turns[:1]
    ptrs = build_pointers(older, max_pointers=20)
    assert len(ptrs) == 1
    assert ptrs[0].kind == "tool_output"
    assert ptrs[0].path == "artifacts/tool_outputs/big.txt"
    assert ptrs[0].turn_id == 0
    block = format_pointers_block(ptrs)
    assert "artifacts/tool_outputs/big.txt" in block
    assert "Recoverable pointers" in block


def test_build_pointers_write_target_and_cap():
    """write_file 路径进 write_target；条数受 max_pointers 限制。"""
    msgs = []
    for i in range(5):
        msgs.append(
            AIMessage(
                content=f"w{i}",
                tool_calls=[
                    {
                        "id": f"id{i}",
                        "name": "write_file",
                        "args": {"path": f"outputs/f{i}.txt", "content": "x"},
                    }
                ],
            )
        )
        msgs.append(
            ToolMessage(content="ok", tool_call_id=f"id{i}", name="write_file")
        )
    older = segment_turns(msgs)
    ptrs = build_pointers(older, max_pointers=3)
    assert len(ptrs) == 3
    assert all(p.kind == "write_target" for p in ptrs)
    assert ptrs[0].path == "outputs/f0.txt"
    assert ptrs[2].path == "outputs/f2.txt"


def test_build_pointers_turn_hint_without_path():
    """无落盘路径时仍有 kind=turn 的 hint。"""
    older = [
        Turn(
            index=2,
            messages=(
                AIMessage(
                    content="thinking",
                    tool_calls=[{"id": "a", "name": "add", "args": {"a": 1, "b": 2}}],
                ),
                ToolMessage(content="3", tool_call_id="a", name="add"),
            ),
        )
    ]
    ptrs = build_pointers(older, max_pointers=10)
    assert len(ptrs) == 1
    assert ptrs[0].kind == "turn"
    assert ptrs[0].path is None
    assert "add" in ptrs[0].hint
    assert ptrs[0].turn_id == 2


def test_pointer_to_line_and_dedupe_path():
    """同 path 去重；to_line 可读。"""
    t0 = Turn(
        index=0,
        messages=(
            AIMessage(content="a", tool_calls=[{"id": "1", "name": "echo", "args": {}}]),
            ToolMessage(
                content=_persisted_tool_text("artifacts/tool_outputs/same.txt"),
                tool_call_id="1",
                name="echo",
            ),
        ),
    )
    t1 = Turn(
        index=1,
        messages=(
            AIMessage(content="b", tool_calls=[{"id": "2", "name": "echo", "args": {}}]),
            ToolMessage(
                content=_persisted_tool_text("artifacts/tool_outputs/same.txt"),
                tool_call_id="2",
                name="echo",
            ),
        ),
    )
    ptrs = build_pointers([t0, t1], max_pointers=10)
    assert len(ptrs) == 1
    line = Pointer(kind="tool_output", path="p.txt", hint="h").to_line()
    assert "[tool_output]" in line and "path=p.txt" in line and "h" in line
