"""CHUNK-ROUTE CR-0：口径常量与后缀表自洽。"""

from __future__ import annotations

from app.search.chunk_route import (
    DEFAULT_SUFFIX_STRATEGY,
    KNOWN_MODES,
    KNOWN_STRATEGIES,
    MODE_AST,
    MODE_AUTO,
    MODE_LINE,
    STRATEGY_LINE,
    STRATEGY_MARKDOWN_HEADER,
    STRATEGY_PYTHON_AST,
    default_strategy_for_suffix,
    normalize_search_chunk_mode,
    suffix_of_path,
)


def test_known_modes_and_strategies() -> None:
    """mode / strategy 集合与计划一致。"""
    assert KNOWN_MODES == {MODE_LINE, MODE_AST, MODE_AUTO}
    assert STRATEGY_PYTHON_AST in KNOWN_STRATEGIES
    assert STRATEGY_MARKDOWN_HEADER in KNOWN_STRATEGIES
    assert STRATEGY_LINE in KNOWN_STRATEGIES


def test_default_suffix_table_matches_cr0_doc() -> None:
    """默认路由表：.py / .md / .mdx。"""
    assert DEFAULT_SUFFIX_STRATEGY[".py"] == STRATEGY_PYTHON_AST
    assert DEFAULT_SUFFIX_STRATEGY[".md"] == STRATEGY_MARKDOWN_HEADER
    assert DEFAULT_SUFFIX_STRATEGY[".mdx"] == STRATEGY_MARKDOWN_HEADER
    assert default_strategy_for_suffix(".txt") == STRATEGY_LINE
    assert default_strategy_for_suffix("java") == STRATEGY_LINE


def test_normalize_search_chunk_mode() -> None:
    """非法 mode 回退 line；大小写不敏感。"""
    assert normalize_search_chunk_mode("AUTO") == MODE_AUTO
    assert normalize_search_chunk_mode("weird") == MODE_LINE
    assert normalize_search_chunk_mode(None) == MODE_LINE


def test_suffix_of_path() -> None:
    """路径后缀提取。"""
    assert suffix_of_path("app/foo.py") == ".py"
    assert suffix_of_path(r"docs\README.MD") == ".md"
    assert suffix_of_path("Makefile") == ""
