"""IDX-INC P1：脏路径登记单测。"""

from __future__ import annotations

import threading

import pytest

from app.search.incremental import (
    DirtyPathSet,
    clear_dirty,
    mark_dirty,
    normalize_index_path,
    peek_dirty,
    take_dirty,
)


@pytest.fixture(autouse=True)
def _reset_global_dirty() -> None:
    """每个用例前后清空进程脏集，避免串测。"""
    clear_dirty()
    yield
    clear_dirty()


def test_normalize_backslash_and_dot_slash() -> None:
    """Windows 分隔符与 ./ 前缀规范成 POSIX。"""
    assert normalize_index_path(r"src\foo.py") == "src/foo.py"
    assert normalize_index_path("./src/foo.py") == "src/foo.py"
    assert normalize_index_path("  a/b  ") == "a/b"
    assert normalize_index_path("") == ""


def test_mark_take_idempotent() -> None:
    """重复 mark 同一路径只保留一份；take 清空。"""
    d = DirtyPathSet()
    d.mark("a.py")
    d.mark(["a.py", "b.py"])
    d.mark(r"a.py")
    assert d.peek() == frozenset({"a.py", "b.py"})
    assert len(d) == 2
    taken = d.take()
    assert taken == frozenset({"a.py", "b.py"})
    assert len(d) == 0
    assert d.take() == frozenset()


def test_module_helpers_roundtrip() -> None:
    """进程级 mark_dirty / take_dirty / peek_dirty。"""
    mark_dirty(r"pkg\mod.py")
    mark_dirty("other.txt")
    assert peek_dirty() == frozenset({"pkg/mod.py", "other.txt"})
    assert take_dirty() == frozenset({"pkg/mod.py", "other.txt"})
    assert peek_dirty() == frozenset()


def test_clear_dirty() -> None:
    """clear 丢弃待刷新信号。"""
    mark_dirty("x.py")
    clear_dirty()
    assert take_dirty() == frozenset()


def test_concurrent_mark_safe() -> None:
    """多线程 mark 不丢路径。"""
    d = DirtyPathSet()
    barrier = threading.Barrier(8)

    def worker(i: int) -> None:
        barrier.wait()
        d.mark(f"f{i}.txt")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert d.peek() == frozenset({f"f{i}.txt" for i in range(8)})
