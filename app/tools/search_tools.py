"""IDX-WS / IDX-INC：semantic_search 工具——hybrid 检索入口，供 Agent 调用。

说明（学习用）：
- 工具入参是「自然语言 query」，不是「文件夹路径」。
- 索引范围由配置决定：WORKSPACE_ROOT + SEARCH_MODE（workspace|corpus）。
- ``SEARCH_INCREMENTAL=true`` 时：写工具打脏标，本入口懒刷新脏 path；
  仅当需要全仓重扫时才 ``rebuild=true``。
- IDX-RECONCILE：再开 ``SEARCH_RECONCILE_ENABLED`` 时，检索前比对文件指纹快照，
  shell / IDE / git 等绕过写工具的增删改也并入同一次增量刷新。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from langchain_core.tools import tool

from app.config import Settings, get_settings
from app.search.embed import Embedder, get_embedder
from app.search.hybrid import HybridIndex, build_hybrid_index, search_hybrid
from app.search.incremental import (
    mark_dirty,
    peek_dirty,
    refresh_hybrid_for_paths,
    take_dirty,
)
from app.search.reconcile import (
    FileFingerprint,
    diff_snapshots,
    snapshot_workspace_files,
)
from app.search.scope import normalize_search_mode
from app.tools.path_sandbox import get_workspace_root


@dataclass
class _SearchCacheEntry:
    """单个工作区配置键对应的混合索引与对账快照缓存。"""

    index: HybridIndex
    snapshot: dict[str, FileFingerprint] | None = None


# 进程内按有效工作区根分槽的线程安全缓存（支持 S3-T1 并发隔离任务互不踩踏）
_cache_lock = threading.RLock()
_cache_slots: dict[tuple, _SearchCacheEntry] = {}
# 兼容旧测试可能直接读取模块级符号
_cached: HybridIndex | None = None
_cached_key: tuple | None = None
_cached_snapshot: dict[str, FileFingerprint] | None = None


def _cache_key(settings: Settings) -> tuple:
    """缓存键：绑定当前生效的实际工作区根（含 S3-T1 隔离根），避免并发任务互串。"""
    effective_root = str(get_workspace_root(settings))
    return (
        effective_root,
        normalize_search_mode(settings),
        settings.search_corpus_dir,
        settings.search_ignore_dirs,
        settings.search_globs,
        settings.search_max_file_bytes,
        settings.search_max_chunks,
        settings.search_chunk_lines,
        settings.search_chunk_overlap,
        settings.embedding_backend,
        settings.embedding_base_url,
        settings.embedding_model,
        settings.hybrid_alpha,
        getattr(settings, "search_vector_backend", "json"),
        getattr(settings, "vec_db_url", ""),
        getattr(settings, "search_chunk_mode", "line"),
    )


def clear_search_index_cache() -> None:
    """测试或源码变更后清空进程内全部索引缓存槽（含对账快照基线）。"""
    global _cached, _cached_key, _cached_snapshot
    with _cache_lock:
        _cache_slots.clear()
        _cached = None
        _cached_key = None
        _cached_snapshot = None


def _reconcile_enabled(settings: Settings) -> bool:
    """对账需同时打开增量刷新与对账开关；增量关闭时保持「改了也要 rebuild」的旧约定。"""
    return bool(getattr(settings, "search_incremental", True)) and bool(
        getattr(settings, "search_reconcile_enabled", True)
    )


def _snapshot_or_none(settings: Settings) -> dict[str, FileFingerprint] | None:
    """对账开时拍文件指纹快照；关闭或扫描失败返回 None（下次检索再补基线）。"""
    if not _reconcile_enabled(settings):
        return None
    try:
        return snapshot_workspace_files(settings=settings)
    except Exception:  # noqa: BLE001 — 拍快照失败不影响检索
        return None


def _full_rebuild(settings: Settings, emb: Embedder, key: tuple) -> HybridIndex:
    """全量重建索引：先拍快照再建（建索引期间的外部改动留给下次对账），清空脏集并同步 PG。"""
    global _cached, _cached_key, _cached_snapshot
    snapshot = _snapshot_or_none(settings)
    idx = build_hybrid_index(settings=settings, embedder=emb)
    take_dirty()  # 全量重建后清空当前工作区根的脏标
    _maybe_sync_cached_to_pg(idx, settings)
    with _cache_lock:
        _cache_slots[key] = _SearchCacheEntry(index=idx, snapshot=snapshot)
        _cached = idx
        _cached_key = key
        _cached_snapshot = snapshot
    return idx


def get_or_build_hybrid_index(
    *,
    settings: Settings | None = None,
    rebuild: bool = False,
    embedder: Embedder | None = None,
) -> HybridIndex:
    """
    懒建 hybrid 索引（按生效工作区根隔离缓存，支持多任务并发检索互不干扰）。

    - ``rebuild=True`` 或缓存未命中：全量建索引，记录文件指纹基线，并清空脏集。
    - 缓存命中：合并两路变化后一次 ``refresh_hybrid_for_paths``——
      写工具登记的脏 path（``SEARCH_INCREMENTAL``），以及对账比出的外部增删改
      （``SEARCH_RECONCILE_ENABLED``）。刷新成功更新基线；失败降级全量重建。
    """
    global _cached, _cached_key, _cached_snapshot
    s = settings or get_settings()
    key = _cache_key(s)
    emb = embedder or get_embedder(s)

    with _cache_lock:
        entry = _cache_slots.get(key)

    if rebuild or entry is None:
        return _full_rebuild(s, emb, key)

    written: frozenset[str] = frozenset()
    if bool(getattr(s, "search_incremental", True)) and peek_dirty():
        written = take_dirty()

    external: frozenset[str] = frozenset()
    new_snapshot = _snapshot_or_none(s)
    if new_snapshot is not None:
        if entry.snapshot is None:
            entry.snapshot = new_snapshot
        else:
            external = diff_snapshots(entry.snapshot, new_snapshot).changed

    paths = written | external
    if not paths:
        return entry.index
    try:
        updated = refresh_hybrid_for_paths(
            entry.index, sorted(paths), settings=s, embedder=emb
        )
        with _cache_lock:
            entry.index = updated
            if new_snapshot is not None:
                entry.snapshot = new_snapshot
            _cached = updated
            _cached_key = key
            _cached_snapshot = entry.snapshot
        return updated
    except Exception:
        # 增量失败：写工具脏标加回并降级全量重建 + 全表写 PG
        mark_dirty(written)
        return _full_rebuild(s, emb, key)


def _maybe_sync_cached_to_pg(index: HybridIndex, settings: Settings) -> None:
    """backend=pgvector 时全量双写 Postgres（仅全量 rebuild 使用；增量见 V4 path sync）。"""
    from app.search.pgvector_store import maybe_sync_hybrid_to_pg

    maybe_sync_hybrid_to_pg(
        index.chunks,
        index.embedding.vectors,
        settings=settings,
    )


def semantic_search_text(
    query: str,
    top_k: int = 5,
    *,
    rebuild: bool = False,
    settings: Settings | None = None,
    embedder: Embedder | None = None,
) -> str:
    """对当前配置的索引范围做 hybrid 检索，返回可读文本（score / path / 摘录）。

    空 query 或异常时返回友好说明，不抛 traceback 给模型。
    """
    s = settings or get_settings()
    q = (query or "").strip()
    if not q:
        return "semantic_search: error: empty query"
    if top_k < 1:
        return "semantic_search: error: top_k must be >= 1"

    mode = normalize_search_mode(s)
    try:
        emb = embedder or get_embedder(s)
        index = get_or_build_hybrid_index(
            settings=s, rebuild=rebuild, embedder=emb
        )
        hits = search_hybrid(
            index,
            q,
            embedder=emb,
            settings=s,
            top_k=int(top_k),
        )
    except Exception as exc:  # noqa: BLE001 — 工具回喂模型，避免未捕获栈
        return f"semantic_search: error: {exc}"

    if not hits:
        return (
            f"semantic_search hits=0 query={q!r} mode={mode}\n"
            "no hits\n"
            "hint: try different keywords; if edits bypassed write tools, "
            "use rebuild=true"
        )

    lines = [
        f"semantic_search hits={len(hits)} query={q!r} mode={mode} "
        f"alpha={hits[0].alpha} chunks={index.size()}",
    ]
    for i, h in enumerate(hits, 1):
        lines.append(
            f"{i}. score={h.score:.4f} bm25={h.bm25_raw:.4f} emb={h.embedding_raw:.4f} "
            f"path={h.path}:{h.start_line}-{h.end_line}"
        )
        preview = h.excerpt.replace("\n", " ").strip()
        if len(preview) > 160:
            preview = preview[:157] + "..."
        lines.append(f"   preview: {preview}")
    lines.append("hint: use read_file on path for full content")
    return "\n".join(lines)


@tool
def semantic_search(query: str, top_k: int = 5, rebuild: bool = False) -> str:
    """Hybrid semantic search over the configured workspace index (not a path argument).

    Index scope comes from WORKSPACE_ROOT + SEARCH_MODE:
    - workspace: whole project tree (minus ignore dirs / size limits)
    - corpus: only SEARCH_CORPUS_DIR (legacy CE-6 demo)

    Use for meaning / topical questions. For exact symbols prefer grep.
    After hits, use read_file on the path. With SEARCH_INCREMENTAL (default),
    writes via write_file/str_replace auto-refresh dirty paths on next search;
    set rebuild=true only for full rescan (e.g. files changed outside those tools).
    """
    return semantic_search_text(query, top_k=top_k, rebuild=rebuild)
