"""STR-REPLACE-DIFF-HINT：str_replace 找不到 old 时逐行比对给出断点，以及评测计数。"""

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings
from app.tools.fs_write import DIFF_HINT_MARKER, str_replace_safe

# 复刻 12-24 bugfix_off_by_one 现场：page_count 下有一行中文 docstring
PAGER = (
    "def paginate(items, page_size):\n"
    "    pages = []\n"
    "    return pages\n"
    "\n"
    "\n"
    "def page_count(total, page_size):\n"
    '    """总条数 total 按每页 page_size 分页后的页数。"""\n'
    "    if page_size <= 0:\n"
    "        raise ValueError(\"page_size must be positive\")\n"
    "    return total // page_size\n"
)


def _write(tmp_path: Path, name: str, text: str) -> Path:
    """按 LF 字节写入初始文件（避免 Windows 文本模式转 CRLF），返回路径。"""
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    return p


def _replace(tmp_path: Path, old: str, **kw) -> str:
    """对 pager.py 调 str_replace_safe（不备份），返回工具结果。"""
    return str_replace_safe("pager.py", old, "X", root=tmp_path, backup=False, **kw)


def test_skipped_docstring_line_is_reported(tmp_path: Path) -> None:
    """漏抄中间的中文 docstring：报漏了文件第 7 行并给原文，替换掉 closest line，附缩短建议。"""
    p = _write(tmp_path, "pager.py", PAGER)
    old = (
        "def page_count(total, page_size):\n"
        "    if page_size <= 0:\n"
        "        raise ValueError(\"page_size must be positive\")\n"
    )
    out = _replace(tmp_path, old)
    assert out.startswith("error: old text not found in pager.py")
    assert DIFF_HINT_MARKER in out
    assert "old starts at file line 6" in out
    assert "old line 2 skips file line 7" in out
    assert "总条数 total" in out
    assert "closest line" not in out
    assert "3-5 unique lines" in out
    assert p.read_text(encoding="utf-8") == PAGER


def test_two_skipped_lines_report_range(tmp_path: Path) -> None:
    """连续漏 2 行：报行号区间 7-8。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "def page_count(total, page_size):\n        raise ValueError(\"page_size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert "old line 2 skips file lines 7-8" in out


def test_changed_line_shows_both_sides(tmp_path: Path) -> None:
    """改了一个字：报 differs，并同时给 old 行和文件行原文。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "    if page_size <= 0:\n        raise ValueError(\"page size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert "old line 2 differs from file line 9" in out
    assert "page size must be positive" in out and "page_size must be positive" in out


def test_indentation_only(tmp_path: Path) -> None:
    """只差缩进：报 indentation/whitespace。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "    if page_size <= 0:\n    raise ValueError(\"page_size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert "old line 2 has different indentation/whitespace from file line 9" in out


def test_extra_line_in_old(tmp_path: Path) -> None:
    """old 多编了一行：报 is not in the file。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "    if page_size <= 0:\n        log(page_size)\n        raise ValueError(\"page_size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert "old line 2 is not in the file" in out
    assert "log(page_size)" in out


def test_past_end_of_file(tmp_path: Path) -> None:
    """old 末尾比文件长：报 run past the end of the file。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "    return total // page_size\n    print('done')\n"
    out = _replace(tmp_path, old)
    assert "old line 2 and after run past the end of the file" in out


def test_first_line_absent_falls_back_to_closest(tmp_path: Path) -> None:
    """首行在文件里不存在：没有断点提示，退回 closest line。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "    if page_siz <= 0:\n        raise ValueError(\"page_size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert DIFF_HINT_MARKER not in out
    assert "closest line 8:" in out


def test_multiple_anchors_pick_longest_match(tmp_path: Path) -> None:
    """首行在文件里出现两处：选往下对上最多的那处（第二处）作锚点。"""
    text = "    x = 1\n    y = 2\n\n    x = 1\n    z = 3\n    w = 4\n"
    _write(tmp_path, "pager.py", text)
    old = "    x = 1\n    z = 3\n    v = 5\n"
    out = _replace(tmp_path, old)
    assert "old starts at file line 4" in out
    assert "old line 3 differs from file line 6" in out


def test_double_escaped_and_skipped_line(tmp_path: Path) -> None:
    """双转义且还原后仍漏行：断点提示与 double-escaped 提示同时出现。"""
    _write(tmp_path, "pager.py", PAGER)
    old = r"def page_count(total, page_size):\n    if page_size <= 0:"
    out = _replace(tmp_path, old)
    assert "old line 2 skips file line 7" in out
    assert "double-escaped" in out


def test_switch_off_keeps_old_message(tmp_path: Path) -> None:
    """开关关：不给断点提示，仍是 closest line（与改动前一致）。"""
    _write(tmp_path, "pager.py", PAGER)
    old = "def page_count(total, page_size):\n    if page_size <= 0:\n"
    out = _replace(tmp_path, old, settings=Settings(str_replace_diff_hint_enabled=False))
    assert DIFF_HINT_MARKER not in out
    assert "closest line 6:" in out


def test_found_old_behaves_as_before(tmp_path: Path) -> None:
    """old 能找到：照常替换成功，不受断点逻辑影响。"""
    p = _write(tmp_path, "pager.py", PAGER)
    out = str_replace_safe(
        "pager.py", "    return total // page_size\n", "    return -(-total // page_size)\n",
        root=tmp_path, backup=False,
    )
    assert out.startswith("ok path=pager.py") and "replacements=1" in out
    assert "-(-total // page_size)" in p.read_text(encoding="utf-8")


def test_all_lines_match_but_block_differs_mentions_whitespace(tmp_path: Path) -> None:
    """逐行都对上但整体不匹配（文件是 CRLF）：提示检查行尾空白与换行符。"""
    _write(tmp_path, "pager.py", PAGER.replace("\n", "\r\n"))
    old = "    if page_size <= 0:\n        raise ValueError(\"page_size must be positive\")\n"
    out = _replace(tmp_path, old)
    assert "every line of old matches file lines 8-9" in out
    assert "CRLF" in out


def _tool(text: str, i: int) -> ToolMessage:
    """构造一条工具结果消息。"""
    return ToolMessage(content=text, tool_call_id=f"c{i}")


def test_metrics_count_hints_and_recovery() -> None:
    """评测计数：提示 → 同文件改成功计 1 次挽回；提示 → 别的文件成功不计；write_file 成功不算挽回。"""
    from evals.eng.runner import extract_metrics

    hint = (
        "error: old text not found in {p}; call read_file first and copy old verbatim from its "
        "output, including indentation and line breaks; mismatch: old starts at file line 6; "
        "old line 2 skips file line 7 (missing from old): 'x'"
    )
    msgs = [
        AIMessage(content=""),
        _tool(hint.format(p="pager.py"), 1),
        _tool(hint.format(p="pager.py"), 2),
        _tool("ok path=pager.py bytes=10 replacements=1 backup=none sha=abc", 3),
        _tool(hint.format(p="cli.py"), 4),
        _tool("ok path=cli.py bytes=10 backup=none sha=abc", 5),
        _tool("ok path=other.py bytes=10 replacements=1 backup=none sha=abc", 6),
        _tool("error: old text not found in x.py; call read_file first; closest line 3: 'y'", 7),
    ]
    m = extract_metrics(msgs)
    assert m["str_replace_diff_hints"] == 3
    assert m["str_replace_hint_recovered"] == 1


def test_report_renders_hint_line() -> None:
    """报告：写入守卫行含「断点提示 N 次（其后改成功 K 次）」。"""
    from evals.eng.report import render_markdown, summarize
    from evals.eng.runner import TaskRun

    def run(tid: str, hints: int, rec: int) -> TaskRun:
        """构造一条带断点提示计数的运行结果。"""
        return TaskRun(
            task_id=tid, difficulty="easy", category="bugfix", attempt=1, mode="live",
            passed=True, status="completed",
            metrics={
                "steps": 3,
                "tool_calls_total": 3,
                "str_replace_diff_hints": hints,
                "str_replace_hint_recovered": rec,
            },
            grade={"passed": True, "checks": [], "changed_files": []},
        )

    s = summarize([run("t1", 2, 1), run("t2", 1, 1), run("t3", 0, 0)])
    assert s["str_replace_diff_hints_total"] == 3
    assert s["str_replace_hint_recovered_total"] == 2
    md = render_markdown({"run_at": "now", "mode": "live", "repeat": 1, "summary": s, "results": []})
    assert "断点提示 3 次（其后改成功 2 次）" in md
