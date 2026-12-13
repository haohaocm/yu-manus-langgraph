"""CHUNK-ROUTE CR-1：resolve_chunk_strategy / chunk_text_by_strategy。"""

from __future__ import annotations

from app.search.chunk_route import (
    STRATEGY_LINE,
    STRATEGY_MARKDOWN_HEADER,
    STRATEGY_PYTHON_AST,
    chunk_text_by_strategy,
    resolve_chunk_strategy,
)


def test_resolve_mode_line_forces_line() -> None:
    """mode=line 时任意后缀都是 line。"""
    assert resolve_chunk_strategy("a.py", "line") == STRATEGY_LINE
    assert resolve_chunk_strategy("a.md", "line") == STRATEGY_LINE


def test_resolve_mode_ast_compat() -> None:
    """mode=ast：仅 .py → python_ast。"""
    assert resolve_chunk_strategy("pkg/x.py", "ast") == STRATEGY_PYTHON_AST
    assert resolve_chunk_strategy("README.md", "ast") == STRATEGY_LINE
    assert resolve_chunk_strategy("Main.java", "ast") == STRATEGY_LINE


def test_resolve_mode_auto_suffix_table() -> None:
    """mode=auto：按后缀表。"""
    assert resolve_chunk_strategy("app/main.py", "auto") == STRATEGY_PYTHON_AST
    assert resolve_chunk_strategy("doc/a.md", "auto") == STRATEGY_MARKDOWN_HEADER
    assert resolve_chunk_strategy("doc/a.mdx", "AUTO") == STRATEGY_MARKDOWN_HEADER
    assert resolve_chunk_strategy("note.txt", "auto") == STRATEGY_LINE
    assert resolve_chunk_strategy("Makefile", "auto") == STRATEGY_LINE


def test_chunk_text_by_strategy_python_keeps_def() -> None:
    """python_ast 策略：整函数一块。"""
    src = "def alpha():\n    return 1\n\ndef beta():\n    return 2\n"
    chunks = chunk_text_by_strategy(
        src, path="m.py", strategy=STRATEGY_PYTHON_AST
    )
    assert any("def alpha" in c.text for c in chunks)
    assert any("def beta" in c.text for c in chunks)


def test_chunk_text_by_strategy_markdown_uses_headers() -> None:
    """CR-2：markdown_header 按标题切，标记同块。"""
    from pathlib import Path

    sample = (
        Path(__file__).resolve().parent / "fixtures" / "chunk_route" / "sample.md"
    ).read_text(encoding="utf-8")
    chunks = chunk_text_by_strategy(
        sample, path="sample.md", strategy=STRATEGY_MARKDOWN_HEADER
    )
    alpha = [c for c in chunks if "CHUNKROUTE_MD_ALPHA begin" in c.text]
    assert len(alpha) == 1
    assert "CHUNKROUTE_MD_ALPHA end" in alpha[0].text
    assert any("md-h" in c.chunk_id for c in chunks)
    # 围栏内 # 不当标题：不应单独因 fence 内注释多切一块异常
    assert any("CHUNKROUTE_MD_GAMMA begin" in c.text for c in chunks)