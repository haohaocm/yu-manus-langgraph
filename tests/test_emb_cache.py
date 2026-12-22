"""EMB-CACHE T0/T1：向量内容哈希缓存与延迟清理单测（离线假 Store / 假 Postgres + 计数假 embedder）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from app.config import Settings
from app.search.embed import HttpOpenAIEmbedder, get_embedder
from app.search.embed_cache import (
    _PRUNE_CAP_SQL,
    _PRUNE_TTL_SQL,
    _PRUNED_DSNS,
    CachedEmbedder,
    PgEmbeddingCache,
    _parse_vector_text,
    _vector_literal,
    content_hash,
    reset_prune_marks,
)


class _CountingEmbedder:
    """计数假 embedder：记录每次调用与收到的文本，返回确定性 4 维向量。"""

    def __init__(self, name: str = "http:bge-m3") -> None:
        self.name = name
        self.dim = 4
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        """把每条文本编成稳定的 4 维向量并记录调用。"""
        self.calls.append(list(texts))
        out: list[list[float]] = []
        for t in texts:
            n = float(sum(ord(c) for c in t) % 97 + 1)
            out.append([n / 100.0, float(len(t)) / 100.0, 0.5, 0.25])
        return out


class _MemCacheStore:
    """内存假缓存 Store：实现 ``EmbeddingCacheStore`` 协议，可注入读写异常。"""

    def __init__(
        self,
        *,
        fail_read: bool = False,
        fail_write: bool = False,
    ) -> None:
        self.data: dict[str, list[float]] = {}
        self.fail_read = fail_read
        self.fail_write = fail_write
        self.read_calls = 0
        self.write_calls = 0

    def get_many(self, hashes: Sequence[str]) -> dict[str, list[float]]:
        """按哈希批量取向量；``fail_read=True`` 时抛连接错误。"""
        self.read_calls += 1
        if self.fail_read:
            raise ConnectionError("pg down on read")
        return {h: list(self.data[h]) for h in hashes if h in self.data}

    def put_many(self, items: Sequence[tuple[str, str, list[float]]]) -> None:
        """批量写入内存表；``fail_write=True`` 时抛连接错误。"""
        self.write_calls += 1
        if self.fail_write:
            raise ConnectionError("pg down on write")
        for h, _model, vec in items:
            self.data[h] = list(vec)


def test_full_hit_second_time_calls_inner_zero_times() -> None:
    """同一批文本算两次：第二次全部命中缓存，底层 embedder 调用 0 次，结果逐个一致。"""
    inner = _CountingEmbedder()
    store = _MemCacheStore()
    emb = CachedEmbedder(inner, store)

    texts = ["alpha", "beta", "gamma"]
    first = emb.embed(texts)
    assert len(inner.calls) == 1
    assert inner.calls[0] == texts

    second = emb.embed(texts)
    assert len(inner.calls) == 1  # 第二次未调底层
    assert second == first
    assert emb.dim == 4


def test_partial_hit_only_computes_missing_and_preserves_order() -> None:
    """改了一个块：只补算 1 段，返回顺序与直算逐个相等。"""
    inner = _CountingEmbedder()
    store = _MemCacheStore()
    emb = CachedEmbedder(inner, store)

    emb.embed(["a", "b", "c"])
    assert len(inner.calls) == 1

    updated = emb.embed(["a", "B_NEW", "c"])
    assert len(inner.calls) == 2
    assert inner.calls[1] == ["B_NEW"]

    # 与全新直算对照顺序和数值
    direct = _CountingEmbedder().embed(["a", "B_NEW", "c"])
    assert updated == direct


def test_duplicate_texts_in_single_batch_computed_once() -> None:
    """同一批里有重复文本：底层只算一次，返回仍保持原长度和顺序。"""
    inner = _CountingEmbedder()
    store = _MemCacheStore()
    emb = CachedEmbedder(inner, store)

    vecs = emb.embed(["dup", "other", "dup"])
    assert inner.calls == [["dup", "other"]]
    assert len(vecs) == 3
    assert vecs[0] == vecs[2]


def test_different_model_name_does_not_hit_old_cache() -> None:
    """模型名进哈希：换模型后不命中旧模型的向量。"""
    store = _MemCacheStore()
    e1 = CachedEmbedder(_CountingEmbedder("http:bge-m3"), store)
    e2 = CachedEmbedder(_CountingEmbedder("http:bge-large"), store)

    e1.embed(["hello"])
    e2.embed(["hello"])
    assert len(e1.inner.calls) == 1
    assert len(e2.inner.calls) == 1
    assert content_hash("http:bge-m3", "hello") != content_hash("http:bge-large", "hello")


def test_read_error_falls_back_to_direct_embed() -> None:
    """缓存读报错（如 PG 断连）：回退直算，结果与底层一致。"""
    inner = _CountingEmbedder()
    emb = CachedEmbedder(inner, _MemCacheStore(fail_read=True))

    vecs = emb.embed(["x", "y"])
    assert inner.calls == [["x", "y"]]
    assert vecs == _CountingEmbedder().embed(["x", "y"])


def test_write_error_still_returns_computed_vectors() -> None:
    """缓存写报错：忽略写入异常，仍正常返回算出的向量。"""
    inner = _CountingEmbedder()
    emb = CachedEmbedder(inner, _MemCacheStore(fail_write=True))

    vecs = emb.embed(["x", "y"])
    assert inner.calls == [["x", "y"]]
    assert vecs == _CountingEmbedder().embed(["x", "y"])


def test_empty_input_skips_cache_and_inner() -> None:
    """空列表不查缓存也不调底层。"""
    inner = _CountingEmbedder()
    store = _MemCacheStore()
    emb = CachedEmbedder(inner, store)

    assert emb.embed([]) == []
    assert store.read_calls == 0
    assert inner.calls == []


def test_vector_literal_roundtrip() -> None:
    """pgvector 字面量编码与解析往返一致。"""
    vec = [0.125, -0.5, 0.0, 1.0]
    assert _parse_vector_text(_vector_literal(vec)) == vec


def test_get_embedder_switch_and_dsn_gating() -> None:
    """开关关闭或 VEC_DB_URL 为空时不套外壳；同时打开且有 DSN 时返回 CachedEmbedder。"""
    s_no_dsn = Settings(embedding_backend="http", vec_db_url="", emb_cache_enabled=True)
    assert isinstance(get_embedder(s_no_dsn), HttpOpenAIEmbedder)

    s_off = Settings(
        embedding_backend="http",
        vec_db_url="postgresql://u:p@127.0.0.1:5432/manus_vec",
        emb_cache_enabled=False,
    )
    assert isinstance(get_embedder(s_off), HttpOpenAIEmbedder)

    s_on = Settings(
        embedding_backend="http",
        vec_db_url="postgresql://u:p@127.0.0.1:5432/manus_vec",
        emb_cache_enabled=True,
    )
    assert isinstance(get_embedder(s_on), CachedEmbedder)


# ---------- T1：延迟清理（内存假 Postgres，只认 embed_cache 用到的几条 SQL） ----------


class _FakePgDb:
    """内存版 embed_cache 表：``rows[hash] = [向量文本, last_used_at]``。"""

    def __init__(self) -> None:
        self.rows: dict[str, list] = {}
        self.now = datetime(2026, 12, 22, 12, 0, 0)
        self.connects = 0
        self.fail = False

    def add(self, h: str, *, days_ago: float) -> None:
        """插入一条最后使用时间为 ``days_ago`` 天前的记录。"""
        self.rows[h] = ["[0.1,0.2]", self.now - timedelta(days=days_ago)]


class _FakeCursor:
    """按 SQL 文本分派到内存表操作的假游标。"""

    def __init__(self, db: _FakePgDb) -> None:
        self.db = db
        self.rowcount = 0
        self._result: list[tuple] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc) -> None:
        return None

    def execute(self, sql: str, params: tuple = ()) -> None:
        """模拟建表 / 过期清理 / 上限清理 / 查询 / 刷新时间。"""
        db = self.db
        if sql.lstrip().startswith("CREATE TABLE"):
            return
        if sql == _PRUNE_TTL_SQL:
            cutoff = db.now - timedelta(days=params[0])
            dead = [h for h, (_, ts) in db.rows.items() if ts < cutoff]
        elif sql == _PRUNE_CAP_SQL:
            ordered = sorted(db.rows, key=lambda h: db.rows[h][1], reverse=True)
            dead = ordered[params[0]:]
        elif sql.startswith("SELECT content_hash"):
            self._result = [(h, db.rows[h][0]) for h in params[0] if h in db.rows]
            return
        elif sql.startswith("UPDATE embed_cache SET last_used_at"):
            for h in params[0]:
                db.rows[h][1] = db.now
            self.rowcount = len(params[0])
            return
        else:
            raise AssertionError(f"unexpected SQL: {sql}")
        for h in dead:
            del db.rows[h]
        self.rowcount = len(dead)

    def fetchall(self) -> list[tuple]:
        return self._result


class _FakeConn:
    """假连接：支持 ``with`` 与 ``cursor()``。"""

    def __init__(self, db: _FakePgDb) -> None:
        self.db = db

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.db)


def _pg_cache(db: _FakePgDb, monkeypatch, **kwargs) -> PgEmbeddingCache:
    """构造连到内存假库的 PgEmbeddingCache，并清空本进程清理标记。"""
    reset_prune_marks()
    cache = PgEmbeddingCache("postgresql://u:p@fake/manus_vec", **kwargs)

    def connect():
        db.connects += 1
        if db.fail:
            raise ConnectionError("pg down")
        return _FakeConn(db)

    monkeypatch.setattr(cache, "_connect", connect)
    return cache


def test_prune_removes_entries_unused_beyond_ttl(monkeypatch) -> None:
    """31 天前最后使用的记录被删；29 天前的保留。"""
    db = _FakePgDb()
    db.add("old", days_ago=31)
    db.add("recent", days_ago=29)
    cache = _pg_cache(db, monkeypatch, ttl_days=30, max_entries=0)

    assert cache.prune() == (1, 0)
    assert set(db.rows) == {"recent"}


def test_prune_over_cap_deletes_least_recently_used(monkeypatch) -> None:
    """超过上限时按最后使用时间删最旧的，直到不超上限。"""
    db = _FakePgDb()
    for i, days in enumerate([5, 1, 9, 3]):
        db.add(f"h{i}", days_ago=days)
    cache = _pg_cache(db, monkeypatch, ttl_days=0, max_entries=2)

    assert cache.prune() == (0, 2)
    assert set(db.rows) == {"h1", "h3"}  # 1 天前、3 天前用过的留下


def test_hit_refreshes_last_used_so_it_survives_prune(monkeypatch) -> None:
    """命中会刷新最后使用时间：老记录被查到一次后，之后的清理不会删它。"""
    db = _FakePgDb()
    db.add("hot", days_ago=40)
    cache = _pg_cache(db, monkeypatch, ttl_days=30, max_entries=0)
    _PRUNED_DSNS.add(cache.dsn)  # 跳过本次首查前的清理，只看刷新效果

    assert "hot" in cache.get_many(["hot"])
    assert db.rows["hot"][1] == db.now
    assert cache.prune() == (0, 0)
    assert "hot" in db.rows


def test_prune_runs_once_per_process_before_first_query(monkeypatch) -> None:
    """首次查询前自动清理一次；同一 DSN 新建实例再查也不重复清理。"""
    db = _FakePgDb()
    db.add("stale", days_ago=60)
    cache = _pg_cache(db, monkeypatch, ttl_days=30, max_entries=0)

    cache.get_many(["x"])
    assert "stale" not in db.rows

    db.add("stale2", days_ago=60)
    again = PgEmbeddingCache(cache.dsn, ttl_days=30, max_entries=0)
    monkeypatch.setattr(again, "_connect", lambda: _FakeConn(db))
    again.get_many(["x"])
    assert "stale2" in db.rows


def test_prune_failure_does_not_break_reads(monkeypatch) -> None:
    """清理连库失败：只记日志，随后的查询照常进行。"""
    db = _FakePgDb()
    db.add("k", days_ago=1)
    cache = _pg_cache(db, monkeypatch)
    real_prune = cache.prune

    def boom():
        raise ConnectionError("prune failed")

    monkeypatch.setattr(cache, "prune", boom)
    assert "k" in cache.get_many(["k"])
    monkeypatch.setattr(cache, "prune", real_prune)


def test_get_embedder_passes_prune_settings() -> None:
    """get_embedder 把 TTL 与上限配置传给缓存。"""
    s = Settings(
        embedding_backend="http",
        vec_db_url="postgresql://u:p@127.0.0.1:5432/manus_vec",
        emb_cache_enabled=True,
        emb_cache_ttl_days=7,
        emb_cache_max_entries=500,
    )
    emb = get_embedder(s)
    assert isinstance(emb, CachedEmbedder)
    assert emb.cache.ttl_days == 7 and emb.cache.max_entries == 500
