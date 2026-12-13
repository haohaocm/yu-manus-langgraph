"""CHUNK-ROUTE CR-2：Markdown 标题切块。"""

from __future__ import annotations

from pathlib import Path

from app.search.chunk_markdown import chunk_markdown_headers
from app.search.chunking import split_line_windows

FIX_DIR = Path(__file__).resolve().parent / "fixtures" / "chunk_route"


def test_sample_md_markers_same_chunk() -> None:
    """标题节内标记 begin/end 同块；含 md-h id。"""
    src = (FIX_DIR / "sample.md").read_text(encoding="utf-8")
    chunks = chunk_markdown_headers(src, path="sample.md")
    alpha = [c for c in chunks if "CHUNKROUTE_MD_ALPHA begin" in c.text]
    assert len(alpha) == 1
    assert "CHUNKROUTE_MD_ALPHA end" in alpha[0].text
    beta = [c for c in chunks if "CHUNKROUTE_MD_BETA begin" in c.text]
    assert len(beta) == 1
    assert any(c.chunk_id.endswith(":md-h") or ":md-h" in c.chunk_id for c in chunks)


def test_no_headers_falls_back_to_line_windows() -> None:
    """无标题文件与 split_line_windows 一致。"""
    src = (FIX_DIR / "no_headers.md").read_text(encoding="utf-8")
    chunks = chunk_markdown_headers(
        src, path="no_headers.md", fallback_window=40, fallback_overlap=10
    )
    expected = split_line_windows(
        src.splitlines(), path="no_headers.md", window=40, overlap=10
    )
    assert [c.chunk_id for c in chunks] == [c.chunk_id for c in expected]


def test_fence_hash_not_heading() -> None:
    """代码围栏内的 # 行不产生标题切分。"""
    src = "# Real\n\nok\n\n```\n# fake\n```\n\n## Next\n\nbody\n"
    chunks = chunk_markdown_headers(src, path="f.md")
    # Real + Next 两节（可能还有空），不应为 fence 内 # fake 单独成节标题
    heads = [c for c in chunks if c.text.lstrip().startswith("#")]
    assert any(c.text.lstrip().startswith("# Real") for c in heads)
    assert any(c.text.lstrip().startswith("## Next") for c in heads)
    assert not any(c.text.strip() == "# fake" for c in chunks)
