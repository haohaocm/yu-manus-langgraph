"""IDX-WS / IDX-INC：semantic_search 工具——hybrid 检索入口，供 Agent 调用。

说明（学习用）：
- 工具入参是「自然语言 query」，不是「文件夹路径」。
- 索引范围由配置决定：WORKSPACE_ROOT + SEARCH_MODE（workspace|corpus）。
- ``SEARCH_INCREMENTAL=true`` 时：写工具打脏标，本入口懒刷新脏 path；
  仅当需要全仓重扫时才 ``rebuild=true``。
"""

from __future__ import annotations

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
from app.search.scope import normalize_search_mode

# 进程内懒缓存：避免每轮工具调用都重切块 / 重 embed
_cached: HybridIndex | None = None
_cached_key: tuple | None = None


def _cache_key(settings: Settings) -> tuple:
    """缓存键：任一影响「扫什么 / 怎么切 / 怎么嵌」的配置变了就失效。"""
    return (
        settings.workspace_root,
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
    """测试或源码变更后清空进程内索引缓存。"""
    global _cached, _cached_key
    _cached = None
    _cached_key = None


def get_or_build_hybrid_index(
    *,
    settings: Settings | None = None,
    rebuild: bool = False,
    embedder: Embedder | None = None,
) -> HybridIndex:
    """
    懒建 hybrid 索引。

    - ``rebuild=True`` 或缓存未命中：全量建索引，并清空脏集。
    - 缓存命中且 ``SEARCH_INCREMENTAL``：若有脏 path，则 ``refresh_hybrid_for_paths``。
    """
    global _cached, _cached_key
    s = settings or get_settings()
    key = _cache_key(s)
    emb = embedder or get_embedder(s)

    if rebuild or _cached is None or _cached_key != key:
        _cached = build_hybrid_index(settings=s, embedder=emb)
        _cached_key = key
        take_dirty()  # 全量重建后脏标无意义
        _maybe_sync_cached_to_pg(_cached, s)
        return _cached

    if bool(getattr(s, "search_incremental", True)) and peek_dirty():
        dirty = take_dirty()
        try:
            # 成功时 refresh 内部已 maybe_sync_dirty_paths_to_pg（V4）
            _cached = refresh_hybrid_for_paths(
                _cached,
                dirty,
                settings=s,
                embedder=emb,
            )
        except Exception:
            # 增量失败：脏标加回并降级全量重建 + 全表写 PG
            mark_dirty(dirty)
            _cached = build_hybrid_index(settings=s, embedder=emb)
            _cached_key = key
            take_dirty()
            _maybe_sync_cached_to_pg(_cached, s)
    return _cached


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
