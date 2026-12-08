"""CE-6：小仓库 retrieval（检索）——chunking / index / semantic_search / explore 路由。"""

from app.search.explore_report import ExploreReport
from app.search.explore_route import (
    SearchRouteConfidence,
    SearchRouteKind,
    SearchRouteVerdict,
    route_search,
    route_search_llm,
    route_search_rules,
)
from app.search.explore_runner import run_explore
from app.search.explore_tools_readonly import (
    EXPLORE_READONLY_TOOL_NAMES,
    load_explore_readonly_tools,
)
from app.search.chunking import (
    TextChunk,
    chunk_corpus,
    chunk_file,
    chunk_sources,
    chunk_workspace,
    iter_scoped_files,
    split_line_windows,
)
from app.search.embed_index import (
    EmbeddingIndex,
    build_and_save_embedding,
    build_embedding_index,
    load_embedding_index,
    save_embedding_index,
    search_embedding,
)
from app.search.hybrid import (
    HybridHit,
    HybridIndex,
    build_and_save_hybrid,
    build_hybrid_index,
    save_hybrid_index,
    search_hybrid,
)
from app.search.incremental import (
    DirtyPathSet,
    clear_dirty,
    mark_dirty,
    peek_dirty,
    refresh_hybrid_for_paths,
    take_dirty,
)
from app.search.index import (
    Bm25Index,
    SearchHit,
    build_and_save_bm25,
    build_bm25_index,
    load_bm25_index,
    save_bm25_index,
    search_bm25,
)

__all__ = [
    "ExploreReport",
    "SearchRouteConfidence",
    "SearchRouteKind",
    "SearchRouteVerdict",
    "route_search",
    "route_search_rules",
    "route_search_llm",
    "run_explore",
    "EXPLORE_READONLY_TOOL_NAMES",
    "load_explore_readonly_tools",
    "TextChunk",
    "chunk_file",
    "chunk_corpus",
    "chunk_workspace",
    "chunk_sources",
    "iter_scoped_files",
    "split_line_windows",
    "Bm25Index",
    "SearchHit",
    "build_bm25_index",
    "save_bm25_index",
    "load_bm25_index",
    "search_bm25",
    "build_and_save_bm25",
    "EmbeddingIndex",
    "build_embedding_index",
    "save_embedding_index",
    "load_embedding_index",
    "search_embedding",
    "build_and_save_embedding",
    "HybridHit",
    "HybridIndex",
    "build_hybrid_index",
    "save_hybrid_index",
    "build_and_save_hybrid",
    "search_hybrid",
    "DirtyPathSet",
    "mark_dirty",
    "take_dirty",
    "peek_dirty",
    "clear_dirty",
    "refresh_hybrid_for_paths",
]
