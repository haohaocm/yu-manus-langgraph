"""IDX-INC P2：按脏 path 刷新 HybridIndex。"""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.search.chunking import chunk_file
from app.search.hybrid import build_hybrid_index, search_hybrid
from app.search.incremental import refresh_hybrid_for_paths


class _FakeEmbedder:
    """离线假 embedder：字符哈希凑固定维向量。"""

    name = "fake:inc"
    dim = 8

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * self.dim
            for i, ch in enumerate(t.encode("utf-8", errors="ignore")[:64]):
                v[i % self.dim] += (ch % 13) / 13.0
            out.append(v)
        return out


def _settings(ws: Path, index_dir: Path) -> Settings:
    """构造隔离 workspace 的检索配置。"""
    return Settings(
        workspace_root=str(ws),
        search_mode="workspace",
        search_index_dir=str(index_dir),
        search_globs="*.txt,*.md",
        search_max_file_bytes=512_000,
        search_max_chunks=8000,
        search_chunk_lines=40,
        search_chunk_overlap=10,
        search_inc_persist=False,
        hybrid_alpha=0.5,
        embedding_backend="http",
    )


def test_refresh_updates_a_keeps_b_vectors(tmp_path: Path) -> None:
    """改 a 后新词可搜；b 的向量字节级保持。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("alpha_old unique_old_token", encoding="utf-8")
    (ws / "b.txt").write_text("bravo_stable other_token", encoding="utf-8")
    index_dir = tmp_path / "idx"
    settings = _settings(ws, index_dir)
    emb = _FakeEmbedder()

    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)
    b_before = [
        list(v)
        for c, v in zip(index.chunks, index.embedding.vectors, strict=True)
        if c.path == "b.txt"
    ]
    assert b_before

    (ws / "a.txt").write_text("alpha_new unique_new_token", encoding="utf-8")
    refreshed = refresh_hybrid_for_paths(
        index,
        ["a.txt"],
        settings=settings,
        embedder=emb,
        workspace=ws,
        persist=False,
    )

    b_after = [
        list(v)
        for c, v in zip(refreshed.chunks, refreshed.embedding.vectors, strict=True)
        if c.path == "b.txt"
    ]
    assert b_after == b_before

    hits_new = search_hybrid(
        refreshed, "unique_new_token", embedder=emb, settings=settings, top_k=5
    )
    assert any(h.path == "a.txt" for h in hits_new)

    # 旧摘录不应再作为 a 的正文
    a_texts = [c.text for c in refreshed.chunks if c.path == "a.txt"]
    assert a_texts
    assert all("unique_old_token" not in t for t in a_texts)
    assert any("unique_new_token" in t for t in a_texts)


def test_refresh_delete_file_removes_path(tmp_path: Path) -> None:
    """删除脏文件后索引不再含该 path。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("to_delete_token", encoding="utf-8")
    (ws / "b.txt").write_text("keep_me", encoding="utf-8")
    settings = _settings(ws, tmp_path / "idx2")
    emb = _FakeEmbedder()
    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)

    (ws / "a.txt").unlink()
    refreshed = refresh_hybrid_for_paths(
        index,
        ["a.txt"],
        settings=settings,
        embedder=emb,
        workspace=ws,
        persist=False,
    )
    assert all(c.path != "a.txt" for c in refreshed.chunks)
    assert any(c.path == "b.txt" for c in refreshed.chunks)


def test_refresh_empty_paths_noop(tmp_path: Path) -> None:
    """空 dirty 列表原样返回。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("x", encoding="utf-8")
    settings = _settings(ws, tmp_path / "idx3")
    emb = _FakeEmbedder()
    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)
    same = refresh_hybrid_for_paths(
        index, [], settings=settings, embedder=emb, workspace=ws, persist=False
    )
    assert same is index


def test_refresh_persist_writes_disk(tmp_path: Path) -> None:
    """persist=true 时写出 chunks.json。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("before", encoding="utf-8")
    # 索引目录须在 workspace 内（resolve_safe）
    index_dir = ws / "artifacts" / "search_index"
    settings = _settings(ws, index_dir)
    emb = _FakeEmbedder()
    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)
    (ws / "a.txt").write_text("after_persist_token", encoding="utf-8")
    refresh_hybrid_for_paths(
        index,
        ["a.txt"],
        settings=settings,
        embedder=emb,
        workspace=ws,
        persist=True,
    )
    chunks_file = index_dir / "chunks.json"
    assert chunks_file.is_file()
    body = chunks_file.read_text(encoding="utf-8")
    assert "after_persist_token" in body


def test_chunk_file_aligns_with_refresh(tmp_path: Path) -> None:
    """刷新后 a 的块数与直接 chunk_file 一致。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("line1\nline2\n", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")
    settings = _settings(ws, tmp_path / "idx5")
    emb = _FakeEmbedder()
    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)
    (ws / "a.txt").write_text("only\n", encoding="utf-8")
    refreshed = refresh_hybrid_for_paths(
        index,
        ["a.txt"],
        settings=settings,
        embedder=emb,
        workspace=ws,
        persist=False,
    )
    direct = chunk_file(ws / "a.txt", rel_path="a.txt", window=40, overlap=10)
    assert len([c for c in refreshed.chunks if c.path == "a.txt"]) == len(direct)
