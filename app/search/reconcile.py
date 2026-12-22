"""
IDX-RECONCILE T0：文件指纹快照与差异比对。

建索引时对「进索引范围」内每个文件只做 ``stat()``，记下 ``(mtime_ns, size)``；
检索前再拍一次，与旧快照比出新增 / 修改 / 删除。不读文件内容，开销只有一次目录扫描。
路径键与 ``TextChunk.path`` 一致：相对工作区根的 POSIX 路径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings, get_settings
from app.search.chunking import iter_corpus_files, iter_scoped_files, resolve_corpus_dir
from app.search.scope import normalize_search_mode
from app.tools.path_sandbox import get_workspace_root


@dataclass(frozen=True)
class FileFingerprint:
    """单个文件的快速指纹：修改时间（纳秒）+ 字节数。"""

    mtime_ns: int
    size: int


@dataclass(frozen=True)
class SnapshotDiff:
    """两次快照的差异；``changed`` 为需交给增量刷新的全部路径。"""

    added: frozenset[str] = field(default_factory=frozenset)
    modified: frozenset[str] = field(default_factory=frozenset)
    deleted: frozenset[str] = field(default_factory=frozenset)

    @property
    def changed(self) -> frozenset[str]:
        """新增、修改、删除三类路径的并集。"""
        return self.added | self.modified | self.deleted

    def is_empty(self) -> bool:
        """没有任何变化时为 True。"""
        return not (self.added or self.modified or self.deleted)


def _scoped_files(settings: Settings, base: Path) -> list[Path]:
    """按当前 search_mode 列出进索引范围的文件（与建索引时的扫描规则一致）。"""
    if normalize_search_mode(settings) == "corpus":
        return iter_corpus_files(resolve_corpus_dir(settings))
    return iter_scoped_files(base, settings=settings)


def snapshot_workspace_files(
    *,
    settings: Settings | None = None,
    workspace: Path | None = None,
) -> dict[str, FileFingerprint]:
    """
    给当前进索引范围内的文件拍快照：``{相对路径: FileFingerprint}``。

    扫描期间被删掉、或已逃出工作区的文件直接跳过，不抛错。
    """
    s = settings or get_settings()
    base = (workspace if workspace is not None else get_workspace_root(s)).resolve()
    if not base.is_dir():
        return {}
    snap: dict[str, FileFingerprint] = {}
    for path in _scoped_files(s, base):
        try:
            rel = path.resolve().relative_to(base).as_posix()
            st = path.stat()
        except (OSError, ValueError):
            continue
        snap[rel] = FileFingerprint(mtime_ns=int(st.st_mtime_ns), size=int(st.st_size))
    return snap


def diff_snapshots(
    old: dict[str, FileFingerprint],
    new: dict[str, FileFingerprint],
) -> SnapshotDiff:
    """比对新旧快照：新有旧无为新增，旧有新无为删除，两边都有但指纹不同为修改。"""
    old_keys, new_keys = set(old), set(new)
    return SnapshotDiff(
        added=frozenset(new_keys - old_keys),
        deleted=frozenset(old_keys - new_keys),
        modified=frozenset(k for k in old_keys & new_keys if old[k] != new[k]),
    )
