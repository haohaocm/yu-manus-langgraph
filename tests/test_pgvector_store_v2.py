"""VEC-DB V2：PgVectorStore 单测（假维可 mock）+ 可选连 VM 的 live 烟测。"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from app.search.chunking import TextChunk
from app.search.pgvector_store import (
    BACKEND_JSON,
    BACKEND_PGVECTOR,
    PgVectorStore,
    default_workspace_id,
    maybe_sync_hybrid_to_pg,
    normalize_search_vector_backend,
)


def test_normalize_backend() -> None:
    """非法 backend 回退 json。"""
    assert normalize_search_vector_backend("json") == BACKEND_JSON
    assert normalize_search_vector_backend("PGVECTOR") == BACKEND_PGVECTOR
    assert normalize_search_vector_backend("nope") == BACKEND_JSON


def test_default_workspace_id_stable() -> None:
    """同一路径生成同一 workspace_id；相对与绝对 resolve 后一致。"""
    from pathlib import Path

    from app.config import Settings

    s = Settings(workspace_root="artifacts/agent_workspace")
    a = default_workspace_id(s)
    b = default_workspace_id(s)
    assert a == b
    assert a.startswith("ws_")
    abs_ws = str((Path.cwd() / "artifacts/agent_workspace").resolve())
    assert default_workspace_id(s, workspace=abs_ws) == a


def test_maybe_sync_noop_when_json() -> None:
    """默认 json 后端不写 PG。"""
    from app.config import Settings

    chunk = TextChunk("a.py:1-1", "a.py", 1, 1, "x")
    s = Settings(search_vector_backend="json", vec_db_url="")
    assert maybe_sync_hybrid_to_pg([chunk], [[0.0] * 8], settings=s) is None


def test_upsert_delete_count_with_mock() -> None:
    """不连库：mock connect，校验 SQL 路径与返回值。"""
    store = PgVectorStore("postgresql://u:p@127.0.0.1:5432/manus_vec", dim=4)
    chunks = [
        TextChunk("a.py:1-2", "a.py", 1, 2, "aa"),
        TextChunk("b.py:1-2", "b.py", 1, 2, "bb"),
    ]
    vectors = [[0.1, 0.2, 0.3, 0.4], [0.4, 0.3, 0.2, 0.1]]

    conn = MagicMock()
    cur = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    conn.__enter__.return_value = conn

    with patch.object(store, "connect", return_value=conn):
        with patch("app.search.pgvector_store.execute_batch") as batch:
            n = store.upsert_chunks("ws_test", chunks, vectors, strategy="line")
            assert n == 2
            assert batch.called

        cur.rowcount = 1
        deleted = store.delete_by_paths("ws_test", ["a.py"])
        assert deleted == 1

        cur.fetchone.return_value = (3,)
        assert store.count("ws_test") == 3


@pytest.mark.integration
def test_live_upsert_delete_search() -> None:
    """集成测试：真连 manus_vec 写入/删除/检索；未启用集成跳过，显式启用却缺 VEC_DB_URL 报错。"""
    from tests.conftest_embed import require_integration

    require_integration("PostgreSQL pgvector (VEC_DB_URL)")
    dsn = (os.environ.get("VEC_DB_URL") or "").strip()
    if not dsn:
        pytest.fail("RUN_INTEGRATION=1 but VEC_DB_URL is not set")
    store = PgVectorStore(dsn, dim=1024)
    wid = "v2_pytest_smoke"

    def pad(seed: int) -> list[float]:
        return [float((seed + i) % 7) / 10.0 for i in range(1024)]

    chunks = [
        TextChunk("live_a.py:1-3", "live_a.py", 1, 3, "def alpha():\n  return 1\n"),
        TextChunk("live_b.py:1-3", "live_b.py", 1, 3, "def beta():\n  return 2\n"),
    ]
    vectors = [pad(1), pad(2)]
    try:
        store.delete_workspace(wid)
        assert store.replace_workspace(wid, chunks, vectors, strategy="python_ast") == 2
        assert store.count(wid) == 2
        assert store.delete_by_paths(wid, ["live_a.py"]) == 1
        assert store.count(wid) == 1
        hits = store.search(wid, pad(2), top_k=1)
        assert hits and hits[0].path == "live_b.py"
    finally:
        store.delete_workspace(wid)
