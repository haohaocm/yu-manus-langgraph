"""CHUNK-ROUTE CR-2：按 Markdown 标题（H1～H3）切块。"""

from __future__ import annotations

import re

from app.search.chunking import TextChunk, split_line_windows

_FALLBACK_WINDOW = 40
_FALLBACK_OVERLAP = 10

# AT1～H3；须空格后有内容，避免单独的 ####
_HEADING_RE = re.compile(r"^(#{1,3})\s+\S")


def _heading_line_indexes(lines: list[str]) -> list[int]:
    """收集标题行 0-based 下标；跳过 fenced code（```）内的行。"""
    indexes: list[int] = []
    in_fence = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if _HEADING_RE.match(line):
            indexes.append(i)
    return indexes


def chunk_markdown_headers(
    source: str,
    *,
    path: str = "doc.md",
    fallback_window: int = _FALLBACK_WINDOW,
    fallback_overlap: int = _FALLBACK_OVERLAP,
) -> list[TextChunk]:
    """
    将 Markdown 按 AT1～H3 标题切成 ``TextChunk``。

    - 每个标题起一块，直到下一标题前一行；标题前的前导另成 ``md-pre`` 块（非空时）。
    - 无标题：回退 ``split_line_windows``。
    - 代码围栏 `` ``` `` 内的 ``#`` 不当标题。
    """
    rel = path.replace("\\", "/")
    lines = source.splitlines()
    if not lines:
        return []

    heads = _heading_line_indexes(lines)
    if not heads:
        return split_line_windows(
            lines,
            path=rel,
            window=fallback_window,
            overlap=fallback_overlap,
        )

    chunks: list[TextChunk] = []

    def _emit(start0: int, end0: int, kind: str) -> None:
        """按 0-based 闭区间发一块；空白跳过。"""
        if end0 < start0:
            return
        text = "\n".join(lines[start0 : end0 + 1])
        if not text.strip():
            return
        start_line = start0 + 1
        end_line = end0 + 1
        chunks.append(
            TextChunk(
                chunk_id=f"{rel}:{start_line}-{end_line}:{kind}",
                path=rel,
                start_line=start_line,
                end_line=end_line,
                text=text,
            )
        )

    if heads[0] > 0:
        _emit(0, heads[0] - 1, "md-pre")

    for j, start0 in enumerate(heads):
        end0 = heads[j + 1] - 1 if j + 1 < len(heads) else len(lines) - 1
        _emit(start0, end0, "md-h")

    return chunks


__all__ = [
    "chunk_markdown_headers",
]
