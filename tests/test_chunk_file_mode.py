"""CHUNK-AST 步骤 2：chunk_file 的 SEARCH_CHUNK_MODE 接入。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.search.chunking import chunk_file, chunk_workspace, normalize_chunk_mode

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "chunk_ast" / "large_structured.py"


def test_normalize_chunk_mode() -> None:
    """非法 mode 回退 line；接受 auto。"""
    assert normalize_chunk_mode("line") == "line"
    assert normalize_chunk_mode("AST") == "ast"
    assert normalize_chunk_mode("auto") == "auto"
    assert normalize_chunk_mode("weird") == "line"
    assert normalize_chunk_mode(None) == "line"


def test_chunk_file_mode_line_vs_ast_on_fixture() -> None:
    """同文件 line/ast 块数与 id 形态不同；ast 含函数级块。"""
    assert FIXTURE.is_file()
    line_chunks = chunk_file(
        FIXTURE, rel_path="large_structured.py", window=40, overlap=10, mode="line"
    )
    ast_chunks = chunk_file(
        FIXTURE, rel_path="large_structured.py", window=40, overlap=10, mode="ast"
    )
    assert line_chunks
    assert ast_chunks
    assert len(ast_chunks) != len(line_chunks)
    assert any(":ast-" in c.chunk_id or c.chunk_id.count(":") >= 2 for c in ast_chunks)
    # 夹具标记函数应整块出现（步骤 1 已测；此处确认经 chunk_file 仍成立）
    marker = [c for c in ast_chunks if "CHUNKAST_MARKER_001 begin" in c.text]
    assert len(marker) == 1
    assert "CHUNKAST_MARKER_001 end" in marker[0].text


def test_chunk_file_mode_ast_non_py_stays_line(tmp_path: Path) -> None:
    """mode=ast 时非 .py 仍走行窗。"""
    md = tmp_path / "note.md"
    md.write_text("\n".join(f"L{i}" for i in range(1, 81)) + "\n", encoding="utf-8")
    chunks = chunk_file(md, rel_path="note.md", window=40, overlap=10, mode="ast")
    assert len(chunks) >= 2
    assert chunks[0].chunk_id == "note.md:1-40"
    assert ":ast-" not in chunks[0].chunk_id


def test_chunk_workspace_honors_search_chunk_mode(tmp_path: Path) -> None:
    """chunk_workspace 读 Settings.search_chunk_mode。"""
    (tmp_path / "mod.py").write_text(
        "def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
        encoding="utf-8",
    )
    settings = Settings(
        workspace_root=str(tmp_path),
        search_chunk_mode="ast",
        search_globs="*.py",
        search_max_chunks=1000,
    )
    chunks = chunk_workspace(settings=settings, workspace=tmp_path, enforce_budget=False)
    assert any("alpha" in c.chunk_id or "def alpha" in c.text for c in chunks)
    assert any("beta" in c.chunk_id or "def beta" in c.text for c in chunks)


def test_chunk_file_mode_auto_routes_py_and_md() -> None:
    """mode=auto：.py 走 AST，.md 走标题切。"""
    md = Path(__file__).resolve().parent / "fixtures" / "chunk_route" / "sample.md"
    py_chunks = chunk_file(
        FIXTURE, rel_path="large_structured.py", window=40, overlap=10, mode="auto"
    )
    md_chunks = chunk_file(md, rel_path="sample.md", window=40, overlap=10, mode="auto")
    assert any("CHUNKAST_MARKER_001 begin" in c.text for c in py_chunks)
    assert any("md-h" in c.chunk_id for c in md_chunks)
    assert any("CHUNKROUTE_MD_ALPHA begin" in c.text for c in md_chunks)
