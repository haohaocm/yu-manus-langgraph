"""
IDX-INC：脏路径登记（P1）+ 按 path 刷新 HybridIndex（P2）。

写盘成功后登记脏路径；检索侧（P3）取出后调用 ``refresh_hybrid_for_paths``。
「增量」= 对该 path 删旧块 → 整文件重切 → 重 embed → 拼回；未脏 path 的向量复用。
"""

from __future__ import annotations

import fnmatch
import threading
from collections.abc import Iterable, Sequence
from pathlib import Path

from app.config import Settings, get_settings
from app.search.chunking import TextChunk, chunk_file, resolve_corpus_dir
from app.search.embed import Embedder, get_embedder
from app.search.embed_index import EmbeddingIndex
from app.search.hybrid import HybridIndex, save_hybrid_index
from app.search.index import build_bm25_index
from app.search.scope import (
    ensure_chunk_budget,
    ignore_dir_names,
    is_file_within_size_limit,
    normalize_search_mode,
    path_has_ignored_dir,
    search_glob_patterns,
)
from app.tools.path_sandbox import (
    PathSandboxError,
    get_scoped_workspace_root,
    get_workspace_root,
    resolve_safe,
)


def normalize_index_path(path: str) -> str:
    """
    把相对工作区路径规范成索引用的 POSIX 键。

    去掉首尾空白与前导 ``./``，统一 ``\\`` → ``/``；空串保持空（调用方应避免）。
    """
    raw = (path or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    # 去掉重复斜杠（保留相对语义，不做绝对 resolve）
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    return "/".join(parts)


class DirtyPathSet:
    """
    进程内脏路径集合：多写工具可并发 ``mark``，检索侧 ``take`` 一次取走并清空。

    线程安全；不跨进程。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paths: set[str] = set()

    def mark(self, paths: Sequence[str] | str) -> None:
        """登记一个或多个相对路径为脏（幂等）。"""
        items: Iterable[str]
        if isinstance(paths, str):
            items = (paths,)
        else:
            items = paths
        with self._lock:
            for p in items:
                key = normalize_index_path(p)
                if key:
                    self._paths.add(key)

    def peek(self) -> frozenset[str]:
        """只读快照当前脏集（不清空）。"""
        with self._lock:
            return frozenset(self._paths)

    def take(self) -> frozenset[str]:
        """原子取出全部脏路径并清空集合。"""
        with self._lock:
            out = frozenset(self._paths)
            self._paths.clear()
            return out

    def clear(self) -> None:
        """清空脏集（测试或强制丢弃待刷新信号）。"""
        with self._lock:
            self._paths.clear()

    def __len__(self) -> int:
        """当前脏路径数量。"""
        with self._lock:
            return len(self._paths)


# 进程单例：未绑定隔离根时使用全局 _DIRTY；S3-T1 隔离任务各自独立槽位避免并发互清
_DIRTY = DirtyPathSet()
_SCOPED_DIRTY_LOCK = threading.Lock()
_SCOPED_DIRTY: dict[str, DirtyPathSet] = {}


def get_dirty_path_set() -> DirtyPathSet:
    """返回当前生效工作区对应的脏路径登记表（隔离任务各自独立）。"""
    scoped = get_scoped_workspace_root()
    if scoped is None:
        return _DIRTY
    key = str(scoped)
    with _SCOPED_DIRTY_LOCK:
        ds = _SCOPED_DIRTY.get(key)
        if ds is None:
            ds = DirtyPathSet()
            _SCOPED_DIRTY[key] = ds
        return ds


def mark_dirty(paths: Sequence[str] | str) -> None:
    """便捷：向当前工作区脏集登记路径。"""
    get_dirty_path_set().mark(paths)


def take_dirty() -> frozenset[str]:
    """便捷：取出并清空当前工作区脏集。"""
    return get_dirty_path_set().take()


def peek_dirty() -> frozenset[str]:
    """便捷：只读查看当前工作区脏集。"""
    return get_dirty_path_set().peek()


def clear_dirty() -> None:
    """便捷：清空默认及所有隔离槽脏集（单测 teardown 常用）。"""
    _DIRTY.clear()
    with _SCOPED_DIRTY_LOCK:
        for ds in _SCOPED_DIRTY.values():
            ds.clear()
        _SCOPED_DIRTY.clear()


def _scan_root(settings: Settings, workspace: Path) -> Path:
    """按 search_mode 决定「可进索引」的扫描根。"""
    if normalize_search_mode(settings) == "corpus":
        return resolve_corpus_dir(settings).resolve()
    return workspace.resolve()


def _file_in_scope(
    abs_path: Path,
    *,
    rel_path: str,
    settings: Settings,
    scan_root: Path,
) -> bool:
    """判断文件是否仍应进入索引（存在、在扫描根内、过 ignore/glob/大小）。"""
    if not abs_path.is_file():
        return False
    try:
        rel_to_root = abs_path.resolve().relative_to(scan_root)
    except ValueError:
        return False
    ignore = ignore_dir_names(settings)
    if path_has_ignored_dir(rel_to_root, ignore):
        return False
    if not is_file_within_size_limit(abs_path, settings):
        return False
    globs = search_glob_patterns(settings)
    name = abs_path.name
    if not any(
        fnmatch.fnmatch(name, g) or fnmatch.fnmatch(rel_path, g) for g in globs
    ):
        return False
    return True


def refresh_hybrid_for_paths(
    index: HybridIndex,
    paths: Sequence[str],
    *,
    settings: Settings | None = None,
    embedder: Embedder | None = None,
    workspace: Path | None = None,
    persist: bool | None = None,
) -> HybridIndex:
    """
    按脏路径增量刷新 hybrid 索引。

    - 删除这些 path 在旧索引中的全部 chunks/vectors
    - 若文件仍存在且在检索 scope 内：整文件 ``chunk_file`` → embed → 追加
    - 未脏 path 的向量原样复用；BM25 按新 chunks 整表重建
    - ``persist`` 默认读 ``search_inc_persist``；true 时 ``save_hybrid_index``
    """
    s = settings or get_settings()
    dirty = {normalize_index_path(p) for p in paths if normalize_index_path(p)}
    if not dirty:
        return index

    if index.bm25.size() != index.size() or index.embedding.size() != index.size():
        raise ValueError("hybrid index size mismatch before refresh")

    kept_chunks: list[TextChunk] = []
    kept_vectors: list[list[float]] = []
    for chunk, vec in zip(index.chunks, index.embedding.vectors, strict=True):
        if normalize_index_path(chunk.path) in dirty:
            continue
        kept_chunks.append(chunk)
        kept_vectors.append(vec)

    base = (workspace if workspace is not None else get_workspace_root(s)).resolve()
    scan = _scan_root(s, base)
    win = int(s.search_chunk_lines)
    ov = int(s.search_chunk_overlap)
    emb = embedder or get_embedder(s)

    new_chunks: list[TextChunk] = []
    for rel in sorted(dirty):
        try:
            abs_path = resolve_safe(rel, root=base, settings=s)
        except PathSandboxError:
            continue
        if not _file_in_scope(abs_path, rel_path=rel, settings=s, scan_root=scan):
            continue
        pieces = chunk_file(
            abs_path,
            rel_path=rel,
            window=win,
            overlap=ov,
            mode=s.search_chunk_mode,
        )
        new_chunks.extend(pieces)

    new_vectors: list[list[float]] = []
    if new_chunks:
        new_vectors = emb.embed([c.text for c in new_chunks])
        if len(new_vectors) != len(new_chunks):
            raise RuntimeError("embedder returned mismatched vector count on refresh")

    all_chunks = kept_chunks + new_chunks
    all_vectors = kept_vectors + new_vectors
    ensure_chunk_budget(len(all_chunks), s)

    dim = index.embedding.dim
    if all_vectors:
        dim = len(all_vectors[0])
        for v in all_vectors:
            if len(v) != dim:
                raise ValueError("inconsistent vector dimensions after refresh")

    bm25 = build_bm25_index(all_chunks, settings=s)
    embedding = EmbeddingIndex(
        chunks=list(all_chunks),
        vectors=list(all_vectors),
        embedder_name=str(
            getattr(emb, "name", None) or index.embedding.embedder_name
        ),
        dim=int(dim or index.embedding.dim or 0),
        backend="embedding",
        corpus_dir=index.embedding.corpus_dir,
        chunk_lines=win,
        chunk_overlap=ov,
    )
    refreshed = HybridIndex(chunks=all_chunks, bm25=bm25, embedding=embedding)

    do_persist = (
        bool(getattr(s, "search_inc_persist", True))
        if persist is None
        else bool(persist)
    )
    if do_persist:
        # 只落本地 JSON；PG 走下面 path 增量，避免全表 replace（VEC-DB V4）
        save_hybrid_index(refreshed, settings=s, sync_pg=False)

    from app.search.pgvector_store import maybe_sync_dirty_paths_to_pg

    maybe_sync_dirty_paths_to_pg(
        sorted(dirty),
        new_chunks,
        new_vectors,
        settings=s,
        workspace=str(base),
    )

    return refreshed
