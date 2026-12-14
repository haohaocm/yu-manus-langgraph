"""VEC-DB V3：search_hybrid 在 pgvector backend 下用 PG 分数（mock）并与 BM25 融合。"""

from __future__ import annotations

from unittest.mock import patch

from app.config import Settings
from app.search.chunking import TextChunk
from app.search.embed_index import EmbeddingIndex
from app.search.hybrid import HybridIndex, search_hybrid
from app.search.index import build_bm25_index
from app.search.pgvector_store import PgVectorHit


class _FixedEmbedder:
    """离线假 embedder：固定返回同一查询向量。"""

    name = "fake:v3"
    dim = 4

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


def _index() -> HybridIndex:
    """两块文本：一块偏 BM25 关键词，一块靠向量分。"""
    chunks = [
        TextChunk("a.txt:1-1", "a.txt", 1, 1, "unique_bm25_token hello"),
        TextChunk("b.txt:1-1", "b.txt", 1, 1, "semantic only blob"),
    ]
    settings = Settings(search_globs="*.txt", search_mode="workspace")
    bm25 = build_bm25_index(chunks, settings=settings)
    emb = EmbeddingIndex(
        chunks=chunks,
        vectors=[[0.0, 1.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]],
        embedder_name="fake",
        dim=4,
        backend="embedding",
    )
    return HybridIndex(chunks=chunks, bm25=bm25, embedding=emb)


class _FakeStore:
    """只实现 search，供 from_settings mock。"""

    def __init__(self, hits: list[PgVectorHit]) -> None:
        self._hits = hits

    def search(self, workspace_id, query_vector, *, top_k=5):
        assert workspace_id
        assert len(query_vector) == 4
        assert top_k >= 1
        return self._hits


def test_search_hybrid_pgvector_uses_pg_scores() -> None:
    """pgvector backend：向量分来自 mock PG；alpha=1 时 top 为 PG 最高分路径。"""
    index = _index()
    settings = Settings(
        search_vector_backend="pgvector",
        vec_db_url="postgresql://u:p@127.0.0.1:5432/manus_vec",
        vec_db_dim=4,
        hybrid_alpha=1.0,
        workspace_root="ws_v3_test",
    )
    fake_hits = [
        PgVectorHit("b.txt:1-1", "b.txt", 1, 1, "semantic only blob", 0.0, 1.0),
        PgVectorHit("a.txt:1-1", "a.txt", 1, 1, "unique_bm25_token hello", 0.5, 0.5),
    ]
    with patch(
        "app.search.pgvector_store.PgVectorStore.from_settings",
        return_value=_FakeStore(fake_hits),
    ):
        hits = search_hybrid(
            index,
            "anything",
            embedder=_FixedEmbedder(),
            settings=settings,
            top_k=1,
        )
    assert hits
    assert hits[0].path == "b.txt"
    assert hits[0].embedding_raw == 1.0


def test_search_hybrid_json_unchanged_path() -> None:
    """json backend 仍用内存 cosine；alpha=1 时 top 为向量更近的 b。"""
    index = _index()
    settings = Settings(search_vector_backend="json", hybrid_alpha=1.0)
    hits = search_hybrid(
        index,
        "q",
        embedder=_FixedEmbedder(),
        settings=settings,
        top_k=1,
    )
    assert hits[0].path == "b.txt"
