"""LOCAL-ESCAPE：str_replace 双重转义自动还原与报错提示。"""

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings
from app.tools.fs_write import _looks_double_escaped, _unescape_once, str_replace_safe

SRC = 'def main():\n    for p in items:\n        p.unlink()\n        print(f"deleted: {p}")\n'
# 模型 JSON 多转义一层后，解析出来的 old：换行是字面「反斜杠 + n」
OLD_DOUBLE = r'for p in items:\n        p.unlink()\n        print(f"deleted: {p}")'


def _write(tmp_path: Path, name: str, text: str) -> Path:
    """在临时工作区按 LF 换行写入初始文件（避免 Windows 文本模式转成 CRLF），返回路径。"""
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    return p


def test_helpers_detect_and_unescape() -> None:
    """辅助函数：只有「无真换行 + 含字面 \\n」才算疑似；还原一层覆盖 \\n \\t \\" \\\\。"""
    assert _looks_double_escaped(r"a\nb")
    assert not _looks_double_escaped("a\nb")
    assert not _looks_double_escaped("plain")
    assert not _looks_double_escaped("a\n" + r"b\nc")
    assert _unescape_once(r'x\n\t\"y\"\\z') == 'x\n\t"y"\\z'
    assert _unescape_once(r"keep \d and \s") == r"keep \d and \s"


def test_double_escaped_old_is_unescaped_and_applied(tmp_path: Path) -> None:
    """双转义多行 old 唯一命中：改成功、结果带 unescaped=true，文件内容正确。"""
    p = _write(tmp_path, "c.py", SRC)
    new = 'for p in items:\n        if dry:\n            continue\n        p.unlink()\n        print(f"deleted: {p}")'
    out = str_replace_safe("c.py", OLD_DOUBLE, new, root=tmp_path, backup=False)
    assert out.startswith("ok ") and "unescaped=true" in out
    assert "if dry:\n            continue" in p.read_text(encoding="utf-8")


def test_double_escaped_new_is_unescaped_too(tmp_path: Path) -> None:
    """new 同样双转义时一起还原，文件里不出现字面 \\n。"""
    p = _write(tmp_path, "c.py", SRC)
    new_double = r'for p in items:\n        p.unlink()\n        print(f"removed: {p}")'
    out = str_replace_safe("c.py", OLD_DOUBLE, new_double, root=tmp_path, backup=False)
    assert "unescaped=true" in out
    text = p.read_text(encoding="utf-8")
    assert 'print(f"removed: {p}")' in text
    assert "\\n" not in text


def test_literal_backslash_n_in_file_matches_directly(tmp_path: Path) -> None:
    """文件本来就含字面 \\n（如字符串字面量）时直接命中，不触发反转义。"""
    p = _write(tmp_path, "s.py", 'MSG = "a\\nb"\n')
    out = str_replace_safe("s.py", r'"a\nb"', r'"a\nc"', root=tmp_path, backup=False)
    assert out.startswith("ok ") and "unescaped" not in out
    assert p.read_text(encoding="utf-8") == 'MSG = "a\\nc"\n'


def test_real_newline_old_not_found_has_no_hint(tmp_path: Path) -> None:
    """old 含真换行时不算疑似：照常报找不到，不追加双转义提示。"""
    _write(tmp_path, "c.py", SRC)
    out = str_replace_safe("c.py", "for q in items:\n    x()", "y", root=tmp_path)
    assert "not found" in out and "double-escaped" not in out


def test_still_not_found_after_unescape_adds_hint(tmp_path: Path) -> None:
    """还原后仍找不到：原报错 + 双转义提示，文件不变。"""
    p = _write(tmp_path, "c.py", SRC)
    out = str_replace_safe("c.py", r"for z in other:\n    z()", "y", root=tmp_path)
    assert "not found" in out and "double-escaped" in out
    assert p.read_text(encoding="utf-8") == SRC


def test_multiple_matches_after_unescape_reported(tmp_path: Path) -> None:
    """还原后命中多处：报多处并注明是反转义后的匹配，文件不变。"""
    src = "x = 1\ny = 2\nx = 1\ny = 2\n"
    p = _write(tmp_path, "m.py", src)
    out = str_replace_safe("m.py", r"x = 1\ny = 2", "z = 3", root=tmp_path)
    assert "found 2 times" in out and "double-escaped" in out
    assert p.read_text(encoding="utf-8") == src


def test_switch_off_keeps_file_and_hints(tmp_path: Path) -> None:
    """开关关：不还原、文件不变，报错里仍提示双转义。"""
    p = _write(tmp_path, "c.py", SRC)
    s = Settings(str_replace_unescape_enabled=False)
    out = str_replace_safe("c.py", OLD_DOUBLE, "y", root=tmp_path, settings=s)
    assert "not found" in out and "double-escaped" in out
    assert p.read_text(encoding="utf-8") == SRC


def test_unescaped_edit_still_goes_through_syntax_guard(tmp_path: Path) -> None:
    """还原后的结果若让 .py 语法不合法，仍被语法守卫挡回，文件不变。"""
    p = _write(tmp_path, "c.py", SRC)
    out = str_replace_safe("c.py", OLD_DOUBLE, r"for p in items:\n    (((", root=tmp_path, backup=False)
    assert out.startswith("error: python syntax error")
    assert p.read_text(encoding="utf-8") == SRC


def test_extract_metrics_counts_unescaped_fixes() -> None:
    """评测指标：只数 ok 开头且带 unescaped=true 的工具结果。"""
    from evals.eng.runner import extract_metrics

    call = {"name": "str_replace", "args": {"path": "a.py", "old": "x", "new": "y"}, "id": "c1"}
    msgs = [
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content="ok path=a.py bytes=10 replacements=1 backup=none unescaped=true", tool_call_id="c1"),
        ToolMessage(content="ok path=a.py bytes=10 replacements=1 backup=none", tool_call_id="c1"),
        ToolMessage(content="error: old text not found in a.py; hint: unescaped=true", tool_call_id="c1"),
    ]
    assert extract_metrics(msgs)["str_replace_unescaped"] == 1


def test_report_summarizes_and_renders_unescaped_fixes() -> None:
    """报告：汇总修复总次数与触发运行数，并在写入守卫行展示。"""
    from evals.eng.report import render_markdown, summarize
    from evals.eng.runner import TaskRun

    def run(task_id: str, fixes: int) -> TaskRun:
        """构造只带修复次数指标的单次运行。"""
        return TaskRun(
            task_id=task_id, difficulty="easy", category="bugfix", attempt=1, mode="live",
            passed=True, status="completed",
            metrics={"steps": 3, "tool_calls_total": 3, "str_replace_unescaped": fixes},
            grade={"passed": True, "checks": [], "changed_files": []},
        )

    s = summarize([run("t1", 2), run("t2", 0), run("t3", 1)])
    assert s["str_replace_unescaped_total"] == 3
    assert s["str_replace_unescaped_runs"] == 2
    md = render_markdown({"run_at": "now", "mode": "live", "repeat": 1, "summary": s, "results": []})
    assert "双转义自动修复 3 次（2 次运行触发）" in md
