"""
EMB-CACHE T0：基于 Postgres（pgvector）的向量内容哈希缓存。

与 ``code_chunks`` 共用 ``VEC_DB_URL`` 指向的 ``manus_vec`` 库，新增 ``embed_cache`` 表：
- 按 ``sha256(model_name + '\\0' + text)`` 存「内容指纹 → 向量」；
- ``CachedEmbedder`` 包装任意 ``Embedder``，命中直接返回、未命中补算并批量 upsert；
- 缓存读写失败时记日志并自动回退直算，不阻断检索。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from typing import Any, Protocol

from app.search.embed import Embedder

try:
    import psycopg2
    from psycopg2.extras import execute_batch
except ImportError:  # pragma: no cover - 依赖未装时由调用方回退直算
    psycopg2 = None  # type: ignore[assignment]
    execute_batch = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS embed_cache (
    content_hash TEXT PRIMARY KEY,
    model_name   TEXT NOT NULL,
    dim          INTEGER NOT NULL,
    embedding    vector NOT NULL,
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_embed_cache_last_used ON embed_cache (last_used_at);
"""

_PRUNE_TTL_SQL = (
    "DELETE FROM embed_cache WHERE last_used_at < NOW() - make_interval(days => %s)"
)
_PRUNE_CAP_SQL = (
    "DELETE FROM embed_cache WHERE content_hash IN ("
    "SELECT content_hash FROM embed_cache ORDER BY last_used_at DESC OFFSET %s)"
)

# 本进程内已执行过清理的 DSN：get_embedder 每次都会新建 PgEmbeddingCache，标记须放模块级
_PRUNED_DSNS: set[str] = set()


def reset_prune_marks() -> None:
    """清空「本进程已清理」标记（单测用，让下一次使用重新触发清理）。"""
    _PRUNED_DSNS.clear()


def content_hash(model_name: str, text: str) -> str:
    """计算「模型名 + 文本」的 sha256 十六进制指纹，换模型自然不撞键。"""
    payload = f"{model_name}\0{text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _vector_literal(vec: Sequence[float]) -> str:
    """把 float 序列编成 pgvector 字面量 ``[a,b,...]``。"""
    return "[" + ",".join(str(float(x)) for x in vec) + "]"


def _parse_vector_text(raw: str) -> list[float]:
    """把 pgvector ``embedding::text``（形如 ``[0.1,0.2]``）解析为 float 列表。"""
    s = (raw or "").strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    if not s:
        return []
    return [float(part) for part in s.split(",")]


class EmbeddingCacheStore(Protocol):
    """向量缓存存储协议，便于离线单测用内存假实现替换 Postgres。"""

    def get_many(self, hashes: Sequence[str]) -> dict[str, list[float]]:
        """批量按哈希取向量，返回命中的 ``{hash: vector}``。"""
        ...

    def put_many(self, items: Sequence[tuple[str, str, list[float]]]) -> None:
        """批量写入 ``(content_hash, model_name, vector)``。"""
        ...


class PgEmbeddingCache:
    """
    操作 ``manus_vec.public.embed_cache``：批量查、批量 upsert，首次使用自动建表。

    复用现有 ``VEC_DB_URL``，与 ``code_chunks`` 同库统一管理。
    """

    def __init__(
        self,
        dsn: str,
        *,
        connect_timeout: int = 8,
        ttl_days: int = 30,
        max_entries: int = 200_000,
    ) -> None:
        """
        用 Postgres DSN 构造；缺 ``psycopg2`` 或空 DSN 时报错。

        ``ttl_days``：超过多少天没被命中就清掉；``max_entries``：总行数上限。
        两者 <= 0 表示关闭对应的清理规则。
        """
        if psycopg2 is None or execute_batch is None:
            raise RuntimeError("psycopg2 is required for PgEmbeddingCache")
        dsn = (dsn or "").strip()
        if not dsn:
            raise ValueError("vec_db_url / dsn is empty")
        self.dsn = dsn
        self.connect_timeout = int(connect_timeout)
        self.ttl_days = int(ttl_days)
        self.max_entries = int(max_entries)
        self._table_ready = False

    def _connect(self):
        """打开一条短连接（调用方用 with 管理事务与关闭）。"""
        return psycopg2.connect(self.dsn, connect_timeout=self.connect_timeout)

    def ensure_table(self, conn: Any | None = None) -> None:
        """确保 ``embed_cache`` 表与索引存在（进程内只执行一次）。"""
        if self._table_ready:
            return
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(_CREATE_TABLE_SQL)
            self._table_ready = True
            return
        with self._connect() as c:
            with c.cursor() as cur:
                cur.execute(_CREATE_TABLE_SQL)
        self._table_ready = True

    def prune(self) -> tuple[int, int]:
        """
        延迟清理：删超过 ``ttl_days`` 没被命中的行，再按 ``last_used_at`` 最旧的删到 ``max_entries`` 以内。

        返回 ``(按过期删除行数, 按上限删除行数)``；规则关闭时对应项为 0。
        """
        ttl_deleted = cap_deleted = 0
        with self._connect() as conn:
            self.ensure_table(conn)
            with conn.cursor() as cur:
                if self.ttl_days > 0:
                    cur.execute(_PRUNE_TTL_SQL, (self.ttl_days,))
                    ttl_deleted = max(0, int(cur.rowcount or 0))
                if self.max_entries > 0:
                    cur.execute(_PRUNE_CAP_SQL, (self.max_entries,))
                    cap_deleted = max(0, int(cur.rowcount or 0))
        return ttl_deleted, cap_deleted

    def maybe_prune_once(self) -> None:
        """本进程内对同一 DSN 只清理一次；清理失败只记日志，不影响缓存读写。"""
        if self.dsn in _PRUNED_DSNS:
            return
        _PRUNED_DSNS.add(self.dsn)
        try:
            ttl_deleted, cap_deleted = self.prune()
        except Exception as exc:  # noqa: BLE001 — 清理失败不阻断检索
            logger.warning("embed_cache prune failed (ignored): %s", exc)
            return
        if ttl_deleted or cap_deleted:
            logger.info(
                "embed_cache pruned: expired=%s over_cap=%s", ttl_deleted, cap_deleted
            )

    def get_many(self, hashes: Sequence[str]) -> dict[str, list[float]]:
        """批量查缓存，命中项顺手刷新 ``last_used_at``；本进程首次查询前先做一次延迟清理。"""
        keys = list(dict.fromkeys(h for h in hashes if h))
        if not keys:
            return {}
        self.maybe_prune_once()
        with self._connect() as conn:
            self.ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT content_hash, embedding::text "
                    "FROM embed_cache WHERE content_hash = ANY(%s)",
                    (keys,),
                )
                found = {str(h): _parse_vector_text(str(vec)) for h, vec in cur.fetchall()}
                if found:
                    cur.execute(
                        "UPDATE embed_cache SET last_used_at = NOW() "
                        "WHERE content_hash = ANY(%s)",
                        (list(found.keys()),),
                    )
            return found

    def put_many(self, items: Sequence[tuple[str, str, list[float]]]) -> None:
        """批量 upsert 向量到 ``embed_cache``。"""
        if not items:
            return
        rows = [
            (h, model_name, len(vec), _vector_literal(vec))
            for h, model_name, vec in items
            if h and vec
        ]
        if not rows:
            return
        sql = (
            "INSERT INTO embed_cache "
            "(content_hash, model_name, dim, embedding, last_used_at, created_at) "
            "VALUES (%s, %s, %s, %s::vector, NOW(), NOW()) "
            "ON CONFLICT (content_hash) DO UPDATE SET "
            "embedding = EXCLUDED.embedding, dim = EXCLUDED.dim, last_used_at = NOW()"
        )
        with self._connect() as conn:
            self.ensure_table(conn)
            with conn.cursor() as cur:
                execute_batch(cur, sql, rows, page_size=200)


class CachedEmbedder:
    """
    带内容哈希缓存的 Embedder 外壳。

    对外保持与底层 ``Embedder`` 相同的 ``name`` / ``dim`` / ``embed``（及可选 ``ping``）接口；
    缓存任何读写异常均记日志并回退直算，不影响主流程。
    """

    def __init__(self, inner: Embedder, cache: EmbeddingCacheStore) -> None:
        """``inner``：底层真实 embedder；``cache``：缓存存储（PG 或单测假实现）。"""
        self.inner = inner
        self.cache = cache
        self.name: str = str(getattr(inner, "name", type(inner).__name__))
        self._dim: int | None = None

    @property
    def dim(self) -> int:
        """返回向量维数：优先取缓存命中或直算后已知维数，否则透传底层。"""
        if self._dim is not None:
            return self._dim
        return int(self.inner.dim)

    def ping(self) -> dict[str, Any]:
        """透传底层 ``ping``（如健康检查端点）。"""
        ping_fn = getattr(self.inner, "ping", None)
        if callable(ping_fn):
            return ping_fn()
        return {"ok": True, "detail": f"cached:{self.name}", "dim": self._dim}

    def embed(self, texts: list[str]) -> list[list[float]]:
        """批量算向量：命中缓存直接返回，未命中部分发给底层 embedder 并写回缓存。"""
        if not texts:
            return []

        hashes = [content_hash(self.name, t) for t in texts]
        unique_hashes = list(dict.fromkeys(hashes))

        try:
            hits = self.cache.get_many(unique_hashes)
        except Exception as exc:  # noqa: BLE001 — 缓存读失败回退直算
            logger.warning("embed_cache read failed, falling back to direct embed: %s", exc)
            vecs = self.inner.embed(texts)
            if vecs and self._dim is None:
                self._dim = len(vecs[0])
            return vecs

        # 收集未命中的去重文本（保持首次出现顺序）
        miss_order: list[tuple[str, str]] = []
        seen_miss: set[str] = set()
        for h, text in zip(hashes, texts, strict=True):
            if h not in hits and h not in seen_miss:
                seen_miss.add(h)
                miss_order.append((h, text))

        if miss_order:
            miss_texts = [t for _, t in miss_order]
            computed = self.inner.embed(miss_texts)
            if len(computed) != len(miss_order):
                raise RuntimeError("embedder returned mismatched vector count")
            to_put: list[tuple[str, str, list[float]]] = []
            for (h, _), vec in zip(miss_order, computed, strict=True):
                hits[h] = vec
                to_put.append((h, self.name, vec))
            try:
                self.cache.put_many(to_put)
            except Exception as exc:  # noqa: BLE001 — 缓存写失败不影响返回结果
                logger.warning("embed_cache write failed (ignored): %s", exc)

        result = [hits[h] for h in hashes]
        if result and self._dim is None:
            self._dim = len(result[0])
        return result
