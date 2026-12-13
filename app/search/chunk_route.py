"""CHUNK-ROUTE：按路径后缀选择切块策略（索引侧，非用户对话分类）。

- CR-0：策略名 / mode / 后缀表常量
- CR-1：``resolve_chunk_strategy`` + ``chunk_text_by_strategy`` 骨架
- CR-3 再接入 ``chunk_file``；本模块单独被调用时**不**自动改现网索引
"""

from __future__ import annotations

from app.search.chunking import TextChunk, split_line_windows

# ----- 策略 id（strategy）-----
STRATEGY_LINE = "line"
STRATEGY_PYTHON_AST = "python_ast"
STRATEGY_MARKDOWN_HEADER = "markdown_header"

KNOWN_STRATEGIES = frozenset(
    {
        STRATEGY_LINE,
        STRATEGY_PYTHON_AST,
        STRATEGY_MARKDOWN_HEADER,
    }
)

# ----- SEARCH_CHUNK_MODE 取值 -----
MODE_LINE = "line"  # 全员行窗（默认，兼容旧行为）
MODE_AST = "ast"  # 兼容旧义：仅 .py → python_ast，其它 → line
MODE_AUTO = "auto"  # 按后缀路由表选策略

KNOWN_MODES = frozenset({MODE_LINE, MODE_AST, MODE_AUTO})

# ----- 默认后缀 → 策略（仅 MODE_AUTO 使用）-----
# 键一律小写、带点；查表前应对 path 取 suffix.lower()
DEFAULT_SUFFIX_STRATEGY: dict[str, str] = {
    ".py": STRATEGY_PYTHON_AST,
    ".md": STRATEGY_MARKDOWN_HEADER,
    ".mdx": STRATEGY_MARKDOWN_HEADER,
}

_FALLBACK_WINDOW = 40
_FALLBACK_OVERLAP = 10


def normalize_search_chunk_mode(mode: str | None) -> str:
    """将 SEARCH_CHUNK_MODE 规范为 line|ast|auto；非法值回退 line。"""
    m = (mode or MODE_LINE).strip().lower()
    return m if m in KNOWN_MODES else MODE_LINE


def suffix_of_path(path: str) -> str:
    """取路径后缀（小写、含点）；无后缀返回空串。"""
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in name or name.startswith("."):
        # ".env" 这类：整名当后缀无扩展 → 无策略后缀
        if name.startswith(".") and name.count(".") == 1:
            return ""
    idx = name.rfind(".")
    if idx < 0:
        return ""
    return name[idx:].lower()


def default_strategy_for_suffix(suffix: str) -> str:
    """查默认路由表；未登记后缀 → line。"""
    key = (suffix or "").lower()
    if key and not key.startswith("."):
        key = f".{key}"
    return DEFAULT_SUFFIX_STRATEGY.get(key, STRATEGY_LINE)


def resolve_chunk_strategy(
    path: str,
    mode: str | None = None,
) -> str:
    """
    根据相对路径与全局 mode 选出策略 id（不读磁盘、不看正文）。

    - ``line``：恒为 ``line``
    - ``ast``：``.py`` → ``python_ast``，其它 → ``line``（兼容旧 ``chunk_file``）
    - ``auto``：查 ``DEFAULT_SUFFIX_STRATEGY``，未登记 → ``line``
    """
    resolved = normalize_search_chunk_mode(mode)
    if resolved == MODE_LINE:
        return STRATEGY_LINE

    suffix = suffix_of_path(path or "")
    if resolved == MODE_AST:
        return STRATEGY_PYTHON_AST if suffix == ".py" else STRATEGY_LINE

    # MODE_AUTO
    return default_strategy_for_suffix(suffix)


def chunk_text_by_strategy(
    text: str,
    *,
    path: str = "module.txt",
    strategy: str | None = None,
    mode: str | None = None,
    window: int = _FALLBACK_WINDOW,
    overlap: int = _FALLBACK_OVERLAP,
) -> list[TextChunk]:
    """
    按策略切一段已读入的文本（骨架）。

    - ``strategy`` 缺省时用 ``resolve_chunk_strategy(path, mode)``
    - ``markdown_header``：CR-2 前先 stub 为行窗，避免空实现
    - ``python_ast``：调现有 ``chunk_python_ast``（失败其内部已回退行窗）
    """
    sid = strategy or resolve_chunk_strategy(path, mode)
    if sid not in KNOWN_STRATEGIES:
        sid = STRATEGY_LINE

    rel = (path or "module.txt").replace("\\", "/")

    if sid == STRATEGY_PYTHON_AST:
        from app.search.chunk_ast import chunk_python_ast

        return chunk_python_ast(
            text,
            path=rel,
            fallback_window=window,
            fallback_overlap=overlap,
        )

    if sid == STRATEGY_MARKDOWN_HEADER:
        from app.search.chunk_markdown import chunk_markdown_headers

        return chunk_markdown_headers(
            text,
            path=rel,
            fallback_window=window,
            fallback_overlap=overlap,
        )

    lines = text.splitlines()
    return split_line_windows(
        lines,
        path=rel,
        window=window,
        overlap=overlap,
    )


__all__ = [
    "DEFAULT_SUFFIX_STRATEGY",
    "KNOWN_MODES",
    "KNOWN_STRATEGIES",
    "MODE_AST",
    "MODE_AUTO",
    "MODE_LINE",
    "STRATEGY_LINE",
    "STRATEGY_MARKDOWN_HEADER",
    "STRATEGY_PYTHON_AST",
    "chunk_text_by_strategy",
    "default_strategy_for_suffix",
    "normalize_search_chunk_mode",
    "resolve_chunk_strategy",
    "suffix_of_path",
]
