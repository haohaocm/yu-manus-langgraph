"""IDX-INC P3：写工具打脏标 + 搜入口懒刷新集成。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.search.incremental import clear_dirty, peek_dirty
from app.tools.fs_write import str_replace_safe, write_text_safe
from app.tools.search_tools import (
    clear_search_index_cache,
    semantic_search_text,
)


class _FakeEmbedder:
    """离线假 embedder。"""

    name = "fake:wire"
    dim = 8

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * self.dim
            for i, ch in enumerate(t.encode("utf-8", errors="ignore")[:64]):
                v[i % self.dim] += (ch % 13) / 13.0
            out.append(v)
        return out


@pytest.fixture(autouse=True)
def _reset_index_state() -> None:
    """清空检索缓存与脏集。"""
    clear_search_index_cache()
    clear_dirty()
    yield
    clear_search_index_cache()
    clear_dirty()


def _settings(ws: Path, *, incremental: bool) -> Settings:
    """隔离 workspace 的检索/写盘配置。"""
    return Settings(
        workspace_root=str(ws),
        search_mode="workspace",
        search_index_dir="artifacts/search_index",
        search_globs="*.txt,*.md",
        search_max_file_bytes=512_000,
        search_max_chunks=8000,
        search_chunk_lines=40,
        search_chunk_overlap=10,
        search_incremental=incremental,
        search_inc_persist=False,
        hybrid_alpha=0.5,
        embedding_backend="http",
        write_backup=False,
    )


def test_write_then_search_sees_new_without_rebuild(tmp_path: Path) -> None:
    """增量开：写后搜无需 rebuild 即命中新词。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = _settings(ws, incremental=True)
    emb = _FakeEmbedder()

    assert write_text_safe(
        "a.txt", "old_wire_token", root=ws, settings=settings
    ).startswith("ok")
    out0 = semantic_search_text(
        "old_wire_token", settings=settings, embedder=emb, rebuild=True
    )
    assert "a.txt" in out0

    assert write_text_safe(
        "a.txt", "new_wire_token fresh_phrase", root=ws, settings=settings
    ).startswith("ok")
    assert peek_dirty() == frozenset({"a.txt"})

    out1 = semantic_search_text(
        "new_wire_token", settings=settings, embedder=emb, rebuild=False
    )
    assert "a.txt" in out1
    assert "new_wire_token" in out1
    assert peek_dirty() == frozenset()


def test_str_replace_marks_dirty(tmp_path: Path) -> None:
    """str_replace 成功也打脏标。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = _settings(ws, incremental=True)
    (ws / "b.txt").write_text("hello world", encoding="utf-8")
    assert str_replace_safe(
        "b.txt", "world", "earth", root=ws, settings=settings
    ).startswith("ok")
    assert peek_dirty() == frozenset({"b.txt"})


def test_incremental_off_search_stale_until_rebuild(tmp_path: Path) -> None:
    """增量关：写后不刷，须 rebuild 才新。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = _settings(ws, incremental=False)
    emb = _FakeEmbedder()

    write_text_safe("a.txt", "stale_only_token", root=ws, settings=settings)
    semantic_search_text(
        "stale_only_token", settings=settings, embedder=emb, rebuild=True
    )

    write_text_safe("a.txt", "after_off_token", root=ws, settings=settings)
    assert peek_dirty() == frozenset()

    stale = semantic_search_text(
        "after_off_token", settings=settings, embedder=emb, rebuild=False
    )
    # 未 rebuild：摘录仍是写前旧正文（假 embedder 仍可能打分命中 path）
    assert "stale_only_token" in stale
    assert "after_off_token" not in stale.split("preview:", 1)[-1]

    fresh = semantic_search_text(
        "after_off_token", settings=settings, embedder=emb, rebuild=True
    )
    assert "a.txt" in fresh
    assert "after_off_token" in fresh.split("preview:", 1)[-1]
