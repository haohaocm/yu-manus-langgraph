"""VEC-DB V2：PostgreSQL + pgvector 写入/按向量查询适配（不接 hybrid 读路径）。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Sequence

from app.config import Settings, get_settings
from app.search.chunking import TextChunk

try:
    import psycopg2
    from psycopg2.extras import execute_batch
except ImportError:  # pragma: no cover - 依赖未装时给出明确错误
    psycopg2 = None  # type: ignore[assignment]
    execute_batch = None  # type: ignore[assignment]


BACKEND_JSON = "json"
BACKEND_PGVECTOR = "pgvector"


def normalize_search_vector_backend(raw: str | None) -> str:
    """将 SEARCH_VECTOR_BACKEND 规范为 json|pgvector；非法值回退 json。"""
    v = (raw or BACKEND_JSON).strip().lower()
    if v in {BACKEND_JSON, BACKEND_PGVECTOR}:
        return v
    return BACKEND_JSON


def default_workspace_id(settings: Settings | None = None, workspace: str | None = None) -> str:
    """
    由工作区路径生成稳定 workspace_id（短哈希），用于多工程隔离。

    优先 ``workspace`` 参数，否则用 settings.workspace_root。
    相对路径会相对进程 cwd resolve，避免「相对 vs 绝对」算出两个 id
    （否则全量写入 A、增量刷新写到 B，读路径对不上）。
    """
    from pathlib import Path

    s = settings or get_settings()
    key = (workspace or s.workspace_root or ".").strip() or "."
    path = Path(key)
    resolved = path.resolve() if path.is_absolute() else (Path.cwd() / path).resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    return f"ws_{digest}"


def _vector_literal(vec: Sequence[float]) -> str:
    """把 float 序列编成 pgvector 文本字面量 ``[a,b,...]``。"""
    return "[" + ",".join(str(float(x)) for x in vec) + "]"


@dataclass
class PgVectorHit:
    """pgvector 单路命中（余弦距离越小越近；score=1-dist 便于观感）。"""

    chunk_id: str
    path: str
    start_line: int
    end_line: int
    content: str
    distance: float
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "distance": self.distance,
            "score": self.score,
            "content": self.content,
        }


class PgVectorStore:
    """
    操作 ``manus_vec.public.code_chunks``：upsert / 按 path 删除 / 按向量 top-k。

    不负责 BM25，也不替换 ``search_hybrid``（那是 V3）。
    """

    def __init__(self, dsn: str, *, dim: int = 1024) -> None:
        """用 Postgres DSN 构造；``dim`` 须与表 ``vector(N)`` 一致。"""
        if psycopg2 is None:
            raise RuntimeError("psycopg2 is required for PgVectorStore; pip install psycopg2-binary")
        dsn = (dsn or "").strip()
        if not dsn:
            raise ValueError("vec_db_url / dsn is empty")
        self.dsn = dsn
        self.dim = int(dim)

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "PgVectorStore":
        """从 Settings 读取 ``vec_db_url`` / ``vec_db_dim`` 构造。"""
        s = settings or get_settings()
        return cls(s.vec_db_url, dim=int(s.vec_db_dim))

    def connect(self):
        """打开一条短连接（调用方负责 close）。"""
        return psycopg2.connect(self.dsn, connect_timeout=8)

    def _check_dim(self, vectors: Sequence[Sequence[float]]) -> None:
        """校验每条向量长度等于配置维数。"""
        for i, v in enumerate(vectors):
            if len(v) != self.dim:
                raise ValueError(f"vector[{i}] dim={len(v)} != expected {self.dim}")

    def count(self, workspace_id: str) -> int:
        """返回某 workspace 下 chunk 行数。"""
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM code_chunks WHERE workspace_id=%s",
                    (workspace_id,),
                )
                return int(cur.fetchone()[0])

    def delete_workspace(self, workspace_id: str) -> int:
        """删除某 workspace 全部行；返回删除行数。"""
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM code_chunks WHERE workspace_id=%s",
                    (workspace_id,),
                )
                n = cur.rowcount
            conn.commit()
        return int(n)

    def delete_by_paths(self, workspace_id: str, paths: Sequence[str]) -> int:
        """按相对 path 列表删除该 workspace 下对应块；空列表不操作。"""
        cleaned = [p.replace("\\", "/").strip() for p in paths if (p or "").strip()]
        if not cleaned:
            return 0
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM code_chunks WHERE workspace_id=%s AND path = ANY(%s)",
                    (workspace_id, cleaned),
                )
                n = cur.rowcount
            conn.commit()
        return int(n)

    def upsert_chunks(
        self,
        workspace_id: str,
        chunks: Sequence[TextChunk],
        vectors: Sequence[Sequence[float]],
        *,
        strategy: str | None = None,
        strategies: Sequence[str | None] | None = None,
    ) -> int:
        """
        按 ``(workspace_id, chunk_id)`` upsert 一批切块与向量。

        ``strategies`` 若提供则须与 chunks 等长；否则统一用 ``strategy``。
        """
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors length mismatch")
        self._check_dim(vectors)
        if strategies is not None and len(strategies) != len(chunks):
            raise ValueError("strategies length mismatch")

        rows: list[tuple] = []
        for i, chunk in enumerate(chunks):
            strat = strategies[i] if strategies is not None else strategy
            rows.append(
                (
                    chunk.chunk_id,
                    workspace_id,
                    chunk.path.replace("\\", "/"),
                    int(chunk.start_line),
                    int(chunk.end_line),
                    chunk.text,
                    _vector_literal(vectors[i]),
                    strat,
                )
            )
        if not rows:
            return 0

        sql = """
            INSERT INTO code_chunks (
                chunk_id, workspace_id, path, start_line, end_line,
                content, embedding, strategy, updated_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s::vector, %s, now()
            )
            ON CONFLICT (workspace_id, chunk_id) DO UPDATE SET
                path = EXCLUDED.path,
                start_line = EXCLUDED.start_line,
                end_line = EXCLUDED.end_line,
                content = EXCLUDED.content,
                embedding = EXCLUDED.embedding,
                strategy = EXCLUDED.strategy,
                updated_at = now()
        """
        with self.connect() as conn:
            with conn.cursor() as cur:
                execute_batch(cur, sql, rows, page_size=100)
            conn.commit()
        return len(rows)

    def replace_workspace(
        self,
        workspace_id: str,
        chunks: Sequence[TextChunk],
        vectors: Sequence[Sequence[float]],
        *,
        strategy: str | None = None,
        strategies: Sequence[str | None] | None = None,
    ) -> int:
        """先清空该 workspace，再 upsert 全量（适合全量 rebuild 写 PG）。"""
        self.delete_workspace(workspace_id)
        return self.upsert_chunks(
            workspace_id,
            chunks,
            vectors,
            strategy=strategy,
            strategies=strategies,
        )

    def search(
        self,
        workspace_id: str,
        query_vector: Sequence[float],
        *,
        top_k: int = 5,
    ) -> list[PgVectorHit]:
        """
        在指定 workspace 内按余弦距离（``<=>``）取 top_k。

        供 V2 自测与后续 V3 向量召回复用；本步不接 hybrid。
        """
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        if len(query_vector) != self.dim:
            raise ValueError(f"query_vector dim={len(query_vector)} != {self.dim}")
        lit = _vector_literal(query_vector)
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT chunk_id, path, start_line, end_line, content,
                           (embedding <=> %s::vector) AS dist
                    FROM code_chunks
                    WHERE workspace_id = %s
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (lit, workspace_id, lit, int(top_k)),
                )
                rows = cur.fetchall()
        hits: list[PgVectorHit] = []
        for chunk_id, path, start_line, end_line, content, dist in rows:
            d = float(dist)
            hits.append(
                PgVectorHit(
                    chunk_id=str(chunk_id),
                    path=str(path),
                    start_line=int(start_line),
                    end_line=int(end_line),
                    content=str(content),
                    distance=d,
                    score=max(0.0, 1.0 - d),
                )
            )
        return hits


def maybe_sync_hybrid_to_pg(
    chunks: Sequence[TextChunk],
    vectors: Sequence[Sequence[float]],
    *,
    settings: Settings | None = None,
    workspace: str | None = None,
    strategy: str | None = None,
) -> int | None:
    """
    若 ``SEARCH_VECTOR_BACKEND=pgvector`` 且配置了 ``VEC_DB_URL``，则全量替换写入 PG。

    返回写入行数；backend 非 pgvector 时返回 None（不落 PG）。
    用于全量 rebuild / ``save_hybrid_index``；脏 path 增量请用 ``maybe_sync_dirty_paths_to_pg``。
    """
    s = settings or get_settings()
    if normalize_search_vector_backend(s.search_vector_backend) != BACKEND_PGVECTOR:
        return None
    if not (s.vec_db_url or "").strip():
        raise ValueError("SEARCH_VECTOR_BACKEND=pgvector requires VEC_DB_URL")
    store = PgVectorStore.from_settings(s)
    wid = default_workspace_id(s, workspace=workspace)
    return store.replace_workspace(wid, chunks, vectors, strategy=strategy)


def maybe_sync_dirty_paths_to_pg(
    paths: Sequence[str],
    new_chunks: Sequence[TextChunk],
    new_vectors: Sequence[Sequence[float]],
    *,
    settings: Settings | None = None,
    workspace: str | None = None,
    strategy: str | None = None,
) -> dict[str, int] | None:
    """
    VEC-DB V4：按脏 path 增量更新 PG。

    1. ``delete_by_paths`` 去掉这些 path 的旧行  
    2. 若有新切块则 ``upsert_chunks``  

    backend 非 pgvector 时返回 None。
    """
    s = settings or get_settings()
    if normalize_search_vector_backend(s.search_vector_backend) != BACKEND_PGVECTOR:
        return None
    if not (s.vec_db_url or "").strip():
        raise ValueError("SEARCH_VECTOR_BACKEND=pgvector requires VEC_DB_URL")
    if len(new_chunks) != len(new_vectors):
        raise ValueError("new_chunks and new_vectors length mismatch")

    store = PgVectorStore.from_settings(s)
    wid = default_workspace_id(s, workspace=workspace)
    deleted = store.delete_by_paths(wid, paths)
    upserted = 0
    if new_chunks:
        upserted = store.upsert_chunks(
            wid,
            new_chunks,
            new_vectors,
            strategy=strategy,
        )
    return {"deleted": int(deleted), "upserted": int(upserted)}
