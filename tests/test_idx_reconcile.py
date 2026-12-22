"""IDX-RECONCILE T0/T1：文件指纹比对，以及检索入口自动对账（只用临时目录和假 embedder，不连 bge）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config import Settings
from app.search.incremental import clear_dirty, mark_dirty
from app.search.reconcile import (
    FileFingerprint,
    diff_snapshots,
    snapshot_workspace_files,
)
from app.tools.search_tools import (
    clear_search_index_cache,
    get_or_build_hybrid_index,
    semantic_search_text,
)


def _settings(root: Path, **extra) -> Settings:
    """临时工作区配置：workspace 模式扫整个 root。"""
    return Settings(workspace_root=str(root), search_mode="workspace", **extra)


def _ws(tmp_path: Path) -> Path:
    """建一个含两个源码文件的小工作区。"""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# notes\n", encoding="utf-8")
    return tmp_path


def _snap(root: Path) -> dict[str, FileFingerprint]:
    """对 root 拍一次快照。"""
    return snapshot_workspace_files(settings=_settings(root), workspace=root)


def test_snapshot_uses_workspace_relative_posix_keys(tmp_path: Path) -> None:
    """快照键是相对工作区的 POSIX 路径，与 TextChunk.path 对得上；值记录了字节数。"""
    root = _ws(tmp_path)
    snap = _snap(root)
    assert set(snap) == {"pkg/a.py", "notes.md"}
    assert snap["notes.md"].size == (root / "notes.md").stat().st_size


def test_no_change_gives_empty_diff(tmp_path: Path) -> None:
    """没有任何外部改动：两次快照差异为空。"""
    root = _ws(tmp_path)
    diff = diff_snapshots(_snap(root), _snap(root))
    assert diff.is_empty()
    assert diff.changed == frozenset()


def test_detects_added_file(tmp_path: Path) -> None:
    """外部新建文件：检出为新增。"""
    root = _ws(tmp_path)
    old = _snap(root)
    (root / "pkg" / "b.py").write_text("def b():\n    pass\n", encoding="utf-8")
    diff = diff_snapshots(old, _snap(root))
    assert diff.added == {"pkg/b.py"}
    assert not diff.modified and not diff.deleted


def test_detects_modified_file_by_size(tmp_path: Path) -> None:
    """外部改了内容导致大小变化：检出为修改。"""
    root = _ws(tmp_path)
    old = _snap(root)
    (root / "pkg" / "a.py").write_text("def a():\n    return 2 + 40\n", encoding="utf-8")
    diff = diff_snapshots(old, _snap(root))
    assert diff.modified == {"pkg/a.py"}
    assert not diff.added and not diff.deleted


def test_detects_modified_file_by_mtime_same_size(tmp_path: Path) -> None:
    """内容等长替换、只有修改时间变了：仍检出为修改。"""
    root = _ws(tmp_path)
    target = root / "pkg" / "a.py"
    old = _snap(root)
    target.write_text("def a():\n    return 9\n", encoding="utf-8")
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    new = _snap(root)
    assert new["pkg/a.py"].size == old["pkg/a.py"].size
    assert diff_snapshots(old, new).modified == {"pkg/a.py"}


def test_detects_deleted_file(tmp_path: Path) -> None:
    """外部删除文件：检出为删除，且计入 changed。"""
    root = _ws(tmp_path)
    old = _snap(root)
    (root / "notes.md").unlink()
    diff = diff_snapshots(old, _snap(root))
    assert diff.deleted == {"notes.md"}
    assert diff.changed == {"notes.md"}


def test_ignored_dir_changes_not_detected(tmp_path: Path) -> None:
    """被忽略目录（.git）里的增改不进快照，也不算变化。"""
    root = _ws(tmp_path)
    old = _snap(root)
    (root / ".git").mkdir()
    (root / ".git" / "hook.py").write_text("x = 1\n", encoding="utf-8")
    new = _snap(root)
    assert ".git/hook.py" not in new
    assert diff_snapshots(old, new).is_empty()


def test_missing_workspace_returns_empty(tmp_path: Path) -> None:
    """工作区目录不存在：返回空快照，不抛错。"""
    missing = tmp_path / "nope"
    assert snapshot_workspace_files(settings=_settings(missing), workspace=missing) == {}


# ---------- T1：检索入口自动对账 ----------


class _RecordingEmbedder:
    """离线假 embedder：记录每次被要求计算的文本，便于断言只重算了变化的文件。"""

    name = "fake:reconcile"
    dim = 8

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        """按字节生成确定性向量，并记录本批文本。"""
        self.batches.append(list(texts))
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * self.dim
            for i, ch in enumerate(t.encode("utf-8", errors="ignore")[:64]):
                v[i % self.dim] += (ch % 13) / 13.0
            out.append(v)
        return out

    def texts_since(self, start: int) -> list[str]:
        """返回第 ``start`` 批之后计算过的全部文本。"""
        return [t for batch in self.batches[start:] for t in batch]


@pytest.fixture
def _clean_index_state():
    """每条 T1 用例前后清空检索缓存（含快照基线）与脏集。"""
    clear_search_index_cache()
    clear_dirty()
    yield
    clear_search_index_cache()
    clear_dirty()


def _search_settings(ws: Path, *, incremental: bool = True, reconcile: bool = True) -> Settings:
    """隔离临时工作区的检索配置：不落盘、不连 PG。"""
    return Settings(
        workspace_root=str(ws),
        search_mode="workspace",
        search_globs="*.txt,*.md",
        search_max_file_bytes=512_000,
        search_max_chunks=8000,
        search_chunk_lines=40,
        search_chunk_overlap=10,
        search_incremental=incremental,
        search_reconcile_enabled=reconcile,
        search_inc_persist=False,
        hybrid_alpha=0.5,
        embedding_backend="http",
        search_vector_backend="json",
        vec_db_url="",
    )


def _build(tmp_path: Path, **kw) -> tuple[Path, Settings, _RecordingEmbedder]:
    """建含 a.txt / b.txt 的工作区并全量建一次索引。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("alpha_token original text", encoding="utf-8")
    (ws / "b.txt").write_text("beta_token other file", encoding="utf-8")
    settings = _search_settings(ws, **kw)
    emb = _RecordingEmbedder()
    get_or_build_hybrid_index(settings=settings, embedder=emb, rebuild=True)
    return ws, settings, emb


def _paths(index) -> set[str]:
    """索引里出现的全部文件路径。"""
    return {c.path for c in index.chunks}


def _text_of(index, path: str) -> str:
    """索引里某文件全部块的拼接正文。"""
    return "\n".join(c.text for c in index.chunks if c.path == path)


def test_t1_external_delete_removed_without_rebuild(tmp_path: Path, _clean_index_state) -> None:
    """外部删文件：不传 rebuild 再检索，该路径从索引和检索结果中消失，且不重算其它文件。"""
    ws, settings, emb = _build(tmp_path)
    mark = len(emb.batches)
    (ws / "b.txt").unlink()

    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert _paths(index) == {"a.txt"}
    assert emb.texts_since(mark) == []
    out = semantic_search_text("beta_token", settings=settings, embedder=emb)
    assert "b.txt" not in out


def test_t1_external_modify_refreshes_only_that_file(tmp_path: Path, _clean_index_state) -> None:
    """外部改文件：直接搜到新内容，只重算被改的文件。"""
    ws, settings, emb = _build(tmp_path)
    mark = len(emb.batches)
    (ws / "a.txt").write_text("alpha_token CHANGED_BY_IDE longer body", encoding="utf-8")

    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert "CHANGED_BY_IDE" in _text_of(index, "a.txt")
    recomputed = emb.texts_since(mark)
    assert recomputed and all("CHANGED_BY_IDE" in t for t in recomputed)


def test_t1_external_add_is_indexed(tmp_path: Path, _clean_index_state) -> None:
    """外部新建文件：下次检索即可搜到，只计算新文件。"""
    ws, settings, emb = _build(tmp_path)
    mark = len(emb.batches)
    (ws / "c.md").write_text("# gamma_token new doc", encoding="utf-8")

    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert "c.md" in _paths(index)
    assert emb.texts_since(mark) == ["# gamma_token new doc"]


def test_t1_no_change_no_recompute(tmp_path: Path, _clean_index_state) -> None:
    """无任何改动：再检索直接复用缓存，0 次重算。"""
    _ws_root, settings, emb = _build(tmp_path)
    mark = len(emb.batches)
    first = get_or_build_hybrid_index(settings=settings, embedder=emb)
    second = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert first is second
    assert emb.texts_since(mark) == []


def test_t1_write_dirty_and_external_merged_in_one_refresh(tmp_path: Path, _clean_index_state) -> None:
    """写工具脏标与外部改动同时存在：合并为一次刷新，两边都更新。"""
    ws, settings, emb = _build(tmp_path)
    mark = len(emb.batches)
    (ws / "a.txt").write_text("alpha_token via write tool", encoding="utf-8")
    mark_dirty("a.txt")
    (ws / "c.md").write_text("# shell_created doc", encoding="utf-8")

    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert "via write tool" in _text_of(index, "a.txt")
    assert "c.md" in _paths(index)
    assert len(emb.batches) - mark == 1


def test_t1_reconcile_switch_off_keeps_old_behavior(tmp_path: Path, _clean_index_state) -> None:
    """SEARCH_RECONCILE_ENABLED=false：外部改动不被感知，需 rebuild 才更新。"""
    ws, settings, emb = _build(tmp_path, reconcile=False)
    (ws / "b.txt").unlink()
    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert "b.txt" in _paths(index)


def test_t1_incremental_off_also_skips_reconcile(tmp_path: Path, _clean_index_state) -> None:
    """SEARCH_INCREMENTAL=false：即使对账开关开着也不对账，保持「改了要 rebuild」的约定。"""
    ws, settings, emb = _build(tmp_path, incremental=False, reconcile=True)
    (ws / "b.txt").unlink()
    index = get_or_build_hybrid_index(settings=settings, embedder=emb)
    assert "b.txt" in _paths(index)
