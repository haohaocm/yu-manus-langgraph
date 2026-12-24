"""RBE-STALE：读 / 写之后文件被改过（指纹变了）时，编辑被拦回要求重读。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.tools.file_fingerprint import fingerprint_bytes, parse_sha_field
from app.tools.fs_tools import read_file_text
from app.tools.fs_write import str_replace_safe, write_text_safe
from app.tools.read_before_edit import BLOCK_PREFIX, STALE_MARKER, block_unread_edits

SRC = "def f():\n    pass\n"


def _settings(*, stale: bool = True):
    """真实 Settings 副本：守卫总开关开，过期检查按参数。"""
    get_settings.cache_clear()
    return get_settings().model_copy(
        update={"read_before_edit_enabled": True, "read_before_edit_stale_check": stale}
    )


def _call(name: str, cid: str, **args) -> dict:
    """构造一个 tool_call 字典。"""
    return {"name": name, "args": args, "id": cid}


def _pair(name: str, cid: str, result: str, **args) -> list:
    """一次工具调用：AI 调用 + 工具结果（结果用真实工具输出）。"""
    return [
        AIMessage(content="", tool_calls=[_call(name, cid, **args)]),
        ToolMessage(content=result, tool_call_id=cid, name=name),
    ]


def _read(tmp_path: Path, cid: str, path: str = "a.py") -> list:
    """真实执行 read_file 并包装成消息对。"""
    return _pair("read_file", cid, read_file_text(path, root=tmp_path), path=path)


def _edit_call(cid: str = "e1", path: str = "a.py") -> dict:
    """末条 AI 消息里的一次 str_replace 编辑。"""
    return _call("str_replace", cid, path=path, old="pass", new="return 1")


def _run(tmp_path: Path, history: list, last_calls: list, *, stale: bool = True):
    """把 history + 末条 AI（last_calls）组成 state，跑守卫。"""
    last = AIMessage(content="", tool_calls=last_calls)
    messages = [HumanMessage(content="改 a.py"), *history, last]
    return block_unread_edits(
        {"messages": messages}, turn_messages=messages, root=tmp_path, settings=_settings(stale=stale)
    )


def _exists(tmp_path: Path, text: str = SRC) -> Path:
    """在工作区按 LF 写一个已存在的 a.py。"""
    p = tmp_path / "a.py"
    p.write_bytes(text.encode("utf-8"))
    return p


def test_tool_results_carry_matching_fingerprint(tmp_path) -> None:
    """read_file 头行、write_file / str_replace 成功结果都带 sha=，且与文件当前内容一致。"""
    p = _exists(tmp_path)
    assert parse_sha_field(read_file_text("a.py", root=tmp_path, limit=1)) == fingerprint_bytes(p.read_bytes())
    out = str_replace_safe("a.py", "pass", "return 1", root=tmp_path, backup=False)
    assert parse_sha_field(out) == fingerprint_bytes(p.read_bytes())
    out = write_text_safe("b.py", "x = 1\n", root=tmp_path, backup=False)
    assert parse_sha_field(out) == fingerprint_bytes((tmp_path / "b.py").read_bytes())


def test_changed_after_read_is_blocked(tmp_path) -> None:
    """读之后文件被外部改了：编辑被摘掉，回喂过期文案，文件不动。"""
    p = _exists(tmp_path)
    history = _read(tmp_path, "r1")
    p.write_bytes(b"def f():\n    pass  # formatted\n")
    state, msgs, paths = _run(tmp_path, history, [_edit_call()])
    assert paths == ["a.py"]
    assert msgs[0].content.startswith(BLOCK_PREFIX) and STALE_MARKER in msgs[0].content
    assert state["messages"][-1].tool_calls == []
    assert p.read_bytes() == b"def f():\n    pass  # formatted\n"


def test_unchanged_after_read_is_allowed(tmp_path) -> None:
    """读之后没变：放行。"""
    _exists(tmp_path)
    _, msgs, paths = _run(tmp_path, _read(tmp_path, "r1"), [_edit_call()])
    assert msgs == [] and paths == []


def test_own_write_then_edit_is_allowed(tmp_path) -> None:
    """自己写完（以写后指纹为准）再改：放行。"""
    _exists(tmp_path)
    history = _read(tmp_path, "r1")
    out = str_replace_safe("a.py", "pass", "return 0", root=tmp_path, backup=False)
    history += _pair("str_replace", "w1", out, path="a.py", old="pass", new="return 0")
    edit = _call("str_replace", "e1", path="a.py", old="return 0", new="return 1")
    _, msgs, _ = _run(tmp_path, history, [edit])
    assert msgs == []


def test_own_write_then_outside_change_is_blocked(tmp_path) -> None:
    """自己写完之后又被外部改：拦。"""
    p = _exists(tmp_path)
    history = _read(tmp_path, "r1")
    out = str_replace_safe("a.py", "pass", "return 0", root=tmp_path, backup=False)
    history += _pair("str_replace", "w1", out, path="a.py", old="pass", new="return 0")
    p.write_bytes(b"def f():\n    return 2\n")
    _, msgs, _ = _run(tmp_path, history, [_edit_call()])
    assert msgs and STALE_MARKER in msgs[0].content


def test_reread_after_change_is_allowed(tmp_path) -> None:
    """读 → 被改 → 重新读：以最后一次读为准，放行。"""
    p = _exists(tmp_path)
    history = _read(tmp_path, "r1")
    p.write_bytes(b"def f():\n    pass  # v2\n")
    history += _read(tmp_path, "r2")
    _, msgs, _ = _run(tmp_path, history, [_edit_call()])
    assert msgs == []


def test_known_without_fingerprint_is_allowed(tmp_path) -> None:
    """读过但结果里没有 sha=（旧格式）：无法判断，不误拦。"""
    p = _exists(tmp_path)
    history = _pair("read_file", "r1", "file=a.py lines=1-2 of 2\ndef f():\n    pass", path="a.py")
    p.write_bytes(b"def f():\n    pass  # changed\n")
    _, msgs, _ = _run(tmp_path, history, [_edit_call()])
    assert msgs == []


def test_stale_check_off_only_checks_unread(tmp_path) -> None:
    """过期检查关：读后被改也放行，但没读仍拦。"""
    p = _exists(tmp_path)
    history = _read(tmp_path, "r1")
    p.write_bytes(b"def f():\n    pass  # changed\n")
    _, msgs, _ = _run(tmp_path, history, [_edit_call()], stale=False)
    assert msgs == []
    _, msgs, _ = _run(tmp_path, [], [_edit_call()], stale=False)
    assert msgs and STALE_MARKER not in msgs[0].content


def test_extract_metrics_counts_stale_blocks() -> None:
    """评测指标：过期拦截单独计数，同时计入没读就改总拦截。"""
    from evals.eng.runner import extract_metrics

    msgs = [
        AIMessage(content="", tool_calls=[_call("str_replace", "e1", path="a.py", old="x", new="y")]),
        ToolMessage(content=f"{BLOCK_PREFIX} a.py exists but was not read in this turn", tool_call_id="e1"),
        ToolMessage(content=f"{BLOCK_PREFIX} a.py {STALE_MARKER} (e.g. by run_shell)", tool_call_id="e1"),
    ]
    m = extract_metrics(msgs)
    assert m["read_before_edit_blocks"] == 2
    assert m["read_before_edit_stale_blocks"] == 1


def test_report_renders_stale_blocks() -> None:
    """报告：写入守卫行展示「其中读后被改 K 次」。"""
    from evals.eng.report import render_markdown, summarize
    from evals.eng.runner import TaskRun

    def run(task_id: str, blocks: int, stale: int) -> TaskRun:
        """构造只带拦截指标的单次运行。"""
        return TaskRun(
            task_id=task_id, difficulty="easy", category="bugfix", attempt=1, mode="live",
            passed=True, status="completed",
            metrics={"steps": 3, "tool_calls_total": 3,
                     "read_before_edit_blocks": blocks, "read_before_edit_stale_blocks": stale},
            grade={"passed": True, "checks": [], "changed_files": []},
        )

    s = summarize([run("t1", 2, 1), run("t2", 1, 1)])
    assert s["read_before_edit_stale_blocks_total"] == 2
    md = render_markdown({"run_at": "now", "mode": "live", "repeat": 1, "summary": s, "results": []})
    assert "没读就改拦截 3 次（2 次运行触发；其中读后被改 2 次）" in md


def test_edit_tool_descriptions_mention_reread_after_change() -> None:
    """工具说明：write_file / str_replace 都提示读后被改须重新 read_file。"""
    from app.tools.fs_write import str_replace, write_file

    for t in (str_replace, write_file):
        assert "changed after your last" in t.description and "again" in t.description, t.name
