"""CHUNK-AST：按 Python 语法结构（函数/类）切块。

MVP：只取模块顶层 ``FunctionDef`` / ``AsyncFunctionDef`` / ``ClassDef``；
类内方法留在类块中。解析失败时回退到行窗 ``split_line_windows``。
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.search.chunking import TextChunk, split_line_windows

# 回退行窗默认（与 Settings 默认一致；纯函数侧不强制读配置）
_FALLBACK_WINDOW = 40
_FALLBACK_OVERLAP = 10


def _is_code_unit(node: ast.AST) -> bool:
    """是否为顶层可单独成块的语法单元。"""
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))


def _unit_name(node: ast.AST) -> str:
    """取函数/类名，供 chunk_id 可读。"""
    name = getattr(node, "name", None)
    return str(name) if name else "unit"


def _slice_lines(lines: list[str], start_line: int, end_line: int) -> str:
    """按 1-based 闭区间切片行并拼文本。"""
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        raise ValueError(f"bad line range {start_line}-{end_line} for {len(lines)} lines")
    return "\n".join(lines[start_line - 1 : end_line])


def _gap_chunks(
    lines: list[str],
    *,
    path: str,
    start_line: int,
    end_line: int,
) -> list[TextChunk]:
    """模块顶层「非函数/类」空隙（import、常量等）切成块；空白则跳过。"""
    if end_line < start_line:
        return []
    text = _slice_lines(lines, start_line, end_line)
    if not text.strip():
        return []
    return [
        TextChunk(
            chunk_id=f"{path}:{start_line}-{end_line}:ast-mod",
            path=path,
            start_line=start_line,
            end_line=end_line,
            text=text,
        )
    ]


def chunk_python_ast(
    source: str,
    *,
    path: str = "module.py",
    fallback_window: int = _FALLBACK_WINDOW,
    fallback_overlap: int = _FALLBACK_OVERLAP,
) -> list[TextChunk]:
    """
    将 Python 源码按顶层函数/类切成 ``TextChunk`` 列表。

    - 成功：每个顶层 def/class 一块（含装饰器起始行到 end_lineno）。
    - 顶层其它语句落入前后空隙块（``ast-mod``）。
    - ``SyntaxError`` / 无 end_lineno 等：回退 ``split_line_windows``。
    """
    rel = path.replace("\\", "/")
    lines = source.splitlines()
    if not lines:
        return []

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return split_line_windows(
            lines,
            path=rel,
            window=fallback_window,
            overlap=fallback_overlap,
        )

    units: list[ast.AST] = [n for n in tree.body if _is_code_unit(n)]
    if not units:
        # 无可切单元：整文件一块（仍优于盲目行窗碎切小文件）
        text = "\n".join(lines)
        return [
            TextChunk(
                chunk_id=f"{rel}:1-{len(lines)}:ast-mod",
                path=rel,
                start_line=1,
                end_line=len(lines),
                text=text,
            )
        ]

    chunks: list[TextChunk] = []
    cursor = 1  # next line to consume (1-based)
    for node in units:
        start = getattr(node, "lineno", None)
        end = getattr(node, "end_lineno", None)
        # 装饰器可能在 lineno 之前
        deco_list = getattr(node, "decorator_list", None) or []
        if deco_list:
            deco_lines = [getattr(d, "lineno", None) for d in deco_list]
            deco_lines = [d for d in deco_lines if isinstance(d, int)]
            if deco_lines:
                start = min([start] + deco_lines) if isinstance(start, int) else min(deco_lines)
        if not isinstance(start, int) or not isinstance(end, int):
            return split_line_windows(
                lines,
                path=rel,
                window=fallback_window,
                overlap=fallback_overlap,
            )
        if start > cursor:
            chunks.extend(_gap_chunks(lines, path=rel, start_line=cursor, end_line=start - 1))
        name = _unit_name(node)
        text = _slice_lines(lines, start, end)
        chunks.append(
            TextChunk(
                chunk_id=f"{rel}:{name}:{start}-{end}",
                path=rel,
                start_line=start,
                end_line=end,
                text=text,
            )
        )
        cursor = end + 1

    if cursor <= len(lines):
        chunks.extend(_gap_chunks(lines, path=rel, start_line=cursor, end_line=len(lines)))
    return chunks


def chunk_python_ast_file(
    file_path: Path | str,
    *,
    rel_path: str | None = None,
    fallback_window: int = _FALLBACK_WINDOW,
    fallback_overlap: int = _FALLBACK_OVERLAP,
) -> list[TextChunk]:
    """读磁盘上的 ``.py`` 文件并 ``chunk_python_ast``；读失败返回空列表。"""
    p = Path(file_path)
    try:
        raw = p.read_bytes()
    except OSError:
        return []
    if b"\x00" in raw[:8000]:
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    path = (rel_path or p.name).replace("\\", "/")
    return chunk_python_ast(
        text,
        path=path,
        fallback_window=fallback_window,
        fallback_overlap=fallback_overlap,
    )


__all__ = [
    "chunk_python_ast",
    "chunk_python_ast_file",
]
