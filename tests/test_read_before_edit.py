"""READ-BEFORE-EDIT T0：改 / 覆盖已存在文件前须本轮已读过（或自己写过）。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.tools.read_before_edit import BLOCK_PREFIX, block_unread_edits


def _settings(enabled: bool = True):
    """真实 Settings 副本，只改守卫开关。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update={"read_before_edit_enabled": enabled})


def _call(name: str, cid: str, **args) -> dict:
    """构造一个 tool_call 字典。"""
    return {"name": name, "args": args, "id": cid}


def _read_pair(cid: str, path: str, content: str = "1\tdef f(): pass") -> list:
    """本轮一次 read_file：AI 调用 + 工具结果。"""
    return [
        AIMessage(content="", tool_calls=[_call("read_file", cid, path=path)]),
        ToolMessage(content=content, tool_call_id=cid, name="read_file"),
    ]


def _run(tmp_path: Path, history: list, last_calls: list, *, enabled: bool = True):
    """把 history + 末条 AI（last_calls）组成 state，跑守卫。"""
    last = AIMessage(content="", tool_calls=last_calls)
    messages = [HumanMessage(content="改 a.py"), *history, last]
    return block_unread_edits(
        {"messages": messages},
        turn_messages=messages,
        root=tmp_path,
        settings=_settings(enabled),
    )


def _exists(tmp_path: Path, name: str = "a.py") -> Path:
    """在工作区建一个已存在文件。"""
    p = tmp_path / name
    p.write_text("def f():\n    pass\n", encoding="utf-8")
    return p


def test_unread_existing_file_is_blocked(tmp_path) -> None:
    """已存在且本轮没读过：str_replace 被摘掉，回喂 read_before_edit 错误。"""
    _exists(tmp_path)
    state, msgs, paths = _run(tmp_path, [], [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")])
    assert paths == ["a.py"]
    assert msgs[0].content.startswith(BLOCK_PREFIX)
    assert msgs[0].tool_call_id == "e1" and msgs[0].name == "str_replace"
    assert state["messages"][-1].tool_calls == []


def test_write_file_overwrite_unread_is_blocked(tmp_path) -> None:
    """write_file 覆盖已存在且未读的文件同样被拦。"""
    _exists(tmp_path)
    _, msgs, paths = _run(tmp_path, [], [_call("write_file", "e1", path="a.py", content="x = 1\n")])
    assert paths == ["a.py"] and msgs


def test_new_file_is_allowed(tmp_path) -> None:
    """目标不存在（新建）：放行。"""
    state, msgs, paths = _run(tmp_path, [], [_call("write_file", "e1", path="new.py", content="x = 1\n")])
    assert msgs == [] and paths == []
    assert state["messages"][-1].tool_calls[0]["id"] == "e1"


def test_read_in_this_turn_is_allowed(tmp_path) -> None:
    """本轮已成功 read_file：放行。"""
    _exists(tmp_path)
    _, msgs, _ = _run(tmp_path, _read_pair("r1", "a.py"), [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")])
    assert msgs == []


def test_self_written_in_this_turn_is_allowed(tmp_path) -> None:
    """本轮自己成功写过（write_file 返回 ok）：放行。"""
    _exists(tmp_path)
    history = [
        AIMessage(content="", tool_calls=[_call("write_file", "w1", path="a.py", content="def f():\n    pass\n")]),
        ToolMessage(content="ok path=a.py bytes=20", tool_call_id="w1", name="write_file"),
    ]
    _, msgs, _ = _run(tmp_path, history, [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")])
    assert msgs == []


def test_read_in_same_message_does_not_count(tmp_path) -> None:
    """同一条 AI 消息里先读后改：读放行，改被拦（改动写于看到读取结果之前）。"""
    _exists(tmp_path)
    state, msgs, paths = _run(
        tmp_path,
        [],
        [
            _call("read_file", "r1", path="a.py"),
            _call("str_replace", "e1", path="a.py", old="pass", new="return 1"),
        ],
    )
    assert paths == ["a.py"]
    assert [c["id"] for c in state["messages"][-1].tool_calls] == ["r1"]


def test_path_spellings_are_normalized(tmp_path) -> None:
    """读 ./a.py、改绝对路径 a.py：视为同一文件，放行。"""
    target = _exists(tmp_path)
    _, msgs, _ = _run(
        tmp_path,
        _read_pair("r1", "./a.py"),
        [_call("str_replace", "e1", path=str(target), old="pass", new="return 1")],
    )
    assert msgs == []


def test_failed_read_does_not_count(tmp_path) -> None:
    """read_file 返回 error：不算读过，仍拦。"""
    _exists(tmp_path)
    _, msgs, _ = _run(
        tmp_path,
        _read_pair("r1", "a.py", content="error: offset must be >= 1"),
        [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")],
    )
    assert len(msgs) == 1


def test_switch_off_never_blocks(tmp_path) -> None:
    """开关关：不拦，state 原样。"""
    _exists(tmp_path)
    state, msgs, paths = _run(
        tmp_path, [], [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")], enabled=False
    )
    assert msgs == [] and paths == []
    assert state["messages"][-1].tool_calls[0]["id"] == "e1"


def test_mixed_batch_only_strips_blocked(tmp_path) -> None:
    """一批里：读别的文件、改已读的 b.py、改未读的 a.py → 只摘 a.py 的改动。"""
    _exists(tmp_path, "a.py")
    _exists(tmp_path, "b.py")
    state, msgs, paths = _run(
        tmp_path,
        _read_pair("r0", "b.py"),
        [
            _call("read_file", "r1", path="c.py"),
            _call("str_replace", "e_b", path="b.py", old="pass", new="return 2"),
            _call("str_replace", "e_a", path="a.py", old="pass", new="return 1"),
        ],
    )
    assert paths == ["a.py"]
    assert [c["id"] for c in state["messages"][-1].tool_calls] == ["r1", "e_b"]
    assert [m.tool_call_id for m in msgs] == ["e_a"]


def test_tools_node_keeps_file_unchanged_and_logs(monkeypatch, tmp_path) -> None:
    """接线：tools 节点里未读就改 → 文件不变、回喂错误、日志 read_before_edit_blocked。"""
    from app.graph.nodes import make_tools_node
    from app.tools.fs_write import str_replace

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("MCP_ENABLED", "false")
    get_settings.cache_clear()
    try:
        target = _exists(tmp_path)
        before = target.read_text(encoding="utf-8")
        state = {
            "messages": [
                HumanMessage(content="改 a.py"),
                AIMessage(content="", tool_calls=[_call("str_replace", "e1", path="a.py", old="pass", new="return 1")]),
            ],
            "step": 1,
            "max_steps": 5,
            "step_logs": [],
            "task_type": "edit",
        }
        out = make_tools_node([str_replace])(state)
        assert target.read_text(encoding="utf-8") == before
        tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
        assert any(str(m.content).startswith(BLOCK_PREFIX) for m in tool_msgs)
        assert any("read_before_edit_blocked=['a.py']" in l for l in out["step_logs"])
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------- T1：评测指标 + 工具说明


def test_extract_metrics_counts_read_before_edit_blocks(tmp_path) -> None:
    """评测指标：守卫真实产出的拦截消息被计入 read_before_edit_blocks，其它工具报错不算。"""
    from evals.eng.runner import extract_metrics

    _exists(tmp_path)
    _, blocked, _ = _run(tmp_path, [], [_call("str_replace", "e1", path="a.py", old="pass", new="return 1")])
    messages = [
        HumanMessage(content="改 a.py"),
        *blocked,
        ToolMessage(content="error: old not found", tool_call_id="x", name="str_replace"),
        ToolMessage(content=f"{BLOCK_PREFIX} b.py exists but was not read", tool_call_id="y", name="write_file"),
    ]
    m = extract_metrics(messages)
    assert m["read_before_edit_blocks"] == 2
    assert m["tool_errors"] == 3


def test_report_summarizes_and_renders_read_before_edit_blocks() -> None:
    """报告：汇总拦截总次数与触发运行数，并在写入守卫行展示。"""
    from evals.eng.report import render_markdown, summarize
    from evals.eng.runner import TaskRun

    def run(task_id: str, blocks: int) -> TaskRun:
        return TaskRun(
            task_id=task_id, difficulty="easy", category="bugfix", attempt=1, mode="live",
            passed=True, status="completed",
            metrics={"steps": 3, "tool_calls_total": 3, "read_before_edit_blocks": blocks},
            grade={"passed": True, "checks": [], "changed_files": []},
        )

    s = summarize([run("t1", 2), run("t2", 0), run("t3", 1)])
    assert s["read_before_edit_blocks_total"] == 3
    assert s["read_before_edit_blocked_runs"] == 2
    md = render_markdown({"run_at": "now", "mode": "live", "repeat": 1, "summary": s, "results": []})
    assert "没读就改拦截 3 次（2 次运行触发；" in md


def test_edit_tool_descriptions_state_read_first_rule() -> None:
    """工具说明：str_replace / write_file 都写明「先在更早一步 read_file，否则 read_before_edit 拒绝」。"""
    from app.tools.fs_write import str_replace, write_file

    for t in (str_replace, write_file):
        desc = t.description
        assert "read_file" in desc and "EARLIER step" in desc, t.name
        assert "error: read_before_edit" in desc, t.name
        assert "same tool-call batch does not count" in desc, t.name