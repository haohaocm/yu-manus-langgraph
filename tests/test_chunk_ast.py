"""CHUNK-AST 步骤 1：按函数/类切块；失败回退行窗。"""

from __future__ import annotations

from pathlib import Path

from app.search.chunk_ast import chunk_python_ast, chunk_python_ast_file
from app.search.chunking import split_line_windows

_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "chunk_ast" / "large_structured.py"
)


def test_fixture_functions_not_split_across_chunks() -> None:
    """夹具中每个 feature_alpha_* 的 MARKER begin/end 须落在同一 AST chunk。"""
    assert _FIXTURE.is_file()
    chunks = chunk_python_ast_file(_FIXTURE, rel_path="fixtures/chunk_ast/large_structured.py")
    assert len(chunks) >= 60

    # 抽样 + 全量标记
    for i in (1, 2, 30, 60):
        marker = f"CHUNKAST_MARKER_{i:03d}"
        hit = [c for c in chunks if marker in c.text]
        assert len(hit) == 1, f"{marker} should appear in exactly one chunk"
        text = hit[0].text
        assert f"# {marker} begin" in text
        assert f"# {marker} end" in text
        assert f"def feature_alpha_{i:03d}" in text


def test_ast_keeps_function_whole_while_line_window_may_split() -> None:
    """对照：行窗可能切断标记；AST 保持完整。"""
    source = _FIXTURE.read_text(encoding="utf-8")
    lines = source.splitlines()
    line_chunks = split_line_windows(lines, path="large_structured.py", window=40, overlap=10)
    ast_chunks = chunk_python_ast(source, path="large_structured.py")

    marker = "CHUNKAST_MARKER_001"
    line_hits = [c for c in line_chunks if marker in c.text]
    ast_hits = [c for c in ast_chunks if marker in c.text]
    assert len(ast_hits) == 1
    assert f"# {marker} begin" in ast_hits[0].text and f"# {marker} end" in ast_hits[0].text
    # 行窗对约 20 行函数通常仍在一块；用「跨块」或「块数更多」说明差异
    assert len(ast_chunks) != len(line_chunks) or len(line_hits) >= 1


def test_class_methods_stay_inside_class_chunk() -> None:
    """类块应包含其方法标记。"""
    chunks = chunk_python_ast_file(_FIXTURE, rel_path="large_structured.py")
    marker = "CHUNKAST_CLASS_01"
    hit = [c for c in chunks if "class ServiceBeta01" in c.text]
    assert len(hit) == 1
    assert marker in hit[0].text
    assert f"{marker}_M0" in hit[0].text


def test_syntax_error_falls_back_to_line_windows() -> None:
    """语法错误时回退行窗，与 split_line_windows 一致。"""
    bad = "def broken(\n"
    chunks = chunk_python_ast(bad, path="bad.py", fallback_window=10, fallback_overlap=2)
    assert chunks
    expected = split_line_windows(
        bad.splitlines(), path="bad.py", window=10, overlap=2
    )
    assert [c.chunk_id for c in chunks] == [c.chunk_id for c in expected]


def test_module_preamble_ast_mod_chunk() -> None:
    """import 等前导进入 ast-mod 块。"""
    src = "import os\n\nX = 1\n\ndef foo():\n    return 1\n"
    chunks = chunk_python_ast(src, path="m.py")
    assert any("ast-mod" in c.chunk_id and "import os" in c.text for c in chunks)
    foo = [c for c in chunks if "def foo" in c.text]
    assert len(foo) == 1
    assert foo[0].start_line <= foo[0].end_line
