"""VEC-DB V4：脏 path 增量写 PG（mock）+ 可选 live。"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import Settings
from app.search.chunking import TextChunk
from app.search.embed_index import EmbeddingIndex
from app.search.hybrid import HybridIndex, build_hybrid_index
from app.search.incremental import refresh_hybrid_for_paths
from app.search.pgvector_store import (
    PgVectorStore,
    default_workspace_id,
    maybe_sync_dirty_paths_to_pg,
)


class _FakeEmbedder:
    """离线假 embedder：字符哈希凑 1024 维（便于 live）或短维（mock）。"""

    def __init__(self, dim: int = 8) -> None:
        self.name = f"fake:v4:{dim}"
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * self.dim
            for i, ch in enumerate(t.encode("utf-8", errors="ignore")[:64]):
                v[i % self.dim] += (ch % 13) / 13.0
            out.append(v)
        return out


def test_maybe_sync_dirty_paths_json_noop() -> None:
    """json backend 不写 PG。"""
    s = Settings(search_vector_backend="json", vec_db_url="")
    assert (
        maybe_sync_dirty_paths_to_pg(
            ["a.py"],
            [TextChunk("a.py:1-1", "a.py", 1, 1, "x")],
            [[0.0] * 8],
            settings=s,
        )
        is None
    )


def test_refresh_calls_dirty_path_sync_not_full_replace(tmp_path: Path) -> None:
    """refresh 时调用 path 增量同步，且 save 时 sync_pg=False。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("alpha_old", encoding="utf-8")
    (ws / "b.txt").write_text("bravo_stable", encoding="utf-8")
    index_dir = ws / "search_index"
    settings = Settings(
        workspace_root=str(ws),
        search_mode="workspace",
        search_index_dir="search_index",
        search_globs="*.txt",
        search_inc_persist=True,
        search_vector_backend="pgvector",
        vec_db_url="postgresql://u:p@127.0.0.1:5432/manus_vec",
        vec_db_dim=8,
    )
    _ = index_dir
    emb = _FakeEmbedder(8)
    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)

    (ws / "a.txt").write_text("alpha_new unique_token", encoding="utf-8")
    calls: list[tuple] = []

    def _fake_dirty(paths, new_chunks, new_vectors, **kwargs):
        calls.append((list(paths), [c.path for c in new_chunks], len(new_vectors)))
        return {"deleted": 1, "upserted": len(new_chunks)}

    with patch(
        "app.search.pgvector_store.maybe_sync_dirty_paths_to_pg",
        side_effect=_fake_dirty,
    ):
        with patch("app.search.pgvector_store.maybe_sync_hybrid_to_pg") as full_sync:
            refresh_hybrid_for_paths(
                index,
                ["a.txt"],
                settings=settings,
                embedder=emb,
                workspace=ws,
                persist=True,
            )
            assert full_sync.call_count == 0

    assert calls
    assert calls[0][0] == ["a.txt"]
    assert "a.txt" in calls[0][1]
    assert "b.txt" not in calls[0][1]


@pytest.mark.integration
def test_live_dirty_path_keeps_other_rows(tmp_path: Path) -> None:
    """集成测试：先写入 a+b，只刷新 a，b 的 chunk_id 仍在 PG；未启用集成跳过，显式启用却缺 VEC_DB_URL 报错。"""
    from tests.conftest_embed import require_integration

    require_integration("PostgreSQL pgvector (VEC_DB_URL)")
    dsn = (os.environ.get("VEC_DB_URL") or "").strip()
    if not dsn:
        pytest.fail("RUN_INTEGRATION=1 but VEC_DB_URL is not set")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("alpha_old", encoding="utf-8")
    (ws / "b.txt").write_text("bravo_keep_token", encoding="utf-8")
    settings = Settings(
        workspace_root=str(ws),
        search_mode="workspace",
        search_index_dir=str(tmp_path / "idx"),
        search_globs="*.txt",
        search_inc_persist=False,
        search_vector_backend="pgvector",
        vec_db_url=dsn,
        vec_db_dim=1024,
    )
    emb = _FakeEmbedder(1024)
    wid = default_workspace_id(settings, workspace=str(ws.resolve()))
    store = PgVectorStore(dsn, dim=1024)
    store.delete_workspace(wid)

    index = build_hybrid_index(settings=settings, embedder=emb, workspace=ws)
    # 全量写入
    from app.search.pgvector_store import maybe_sync_hybrid_to_pg

    maybe_sync_hybrid_to_pg(
        index.chunks,
        index.embedding.vectors,
        settings=settings,
        workspace=str(ws.resolve()),
    )
    before_b = [
        r
        for r in _chunk_ids(store, wid)
        if r.startswith("b.txt:")
    ]
    assert before_b

    (ws / "a.txt").write_text("alpha_new refreshed", encoding="utf-8")
    refresh_hybrid_for_paths(
        index,
        ["a.txt"],
        settings=settings,
        embedder=emb,
        workspace=ws,
        persist=False,
    )
    after_ids = _chunk_ids(store, wid)
    after_b = [r for r in after_ids if r.startswith("b.txt:")]
    assert after_b == before_b
    assert any(r.startswith("a.txt:") for r in after_ids)
    store.delete_workspace(wid)


def _chunk_ids(store: PgVectorStore, workspace_id: str) -> list[str]:
    """列出某 workspace 全部 chunk_id。"""
    with store.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT chunk_id FROM code_chunks WHERE workspace_id=%s ORDER BY 1",
                (workspace_id,),
            )
            return [str(r[0]) for r in cur.fetchall()]
