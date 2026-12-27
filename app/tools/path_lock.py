"""
工作区路径读写锁（路径感知并行 · S5 / L3）。

与 ``tool_batch_scheduler``（切批排班）互补：本模块在**真正执行**工具时互斥，
防止同路径写读重叠、shell 与 FS 踩踏。不负责决定 tool_calls 的批次顺序。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.tools.path_sandbox import get_scoped_workspace_root

# 全局闸：shell 独占写；FS 操作持共享读。保证同工作区内 shell 与文件工具不并行踩踏
_WORKSPACE_GATE_KEY = "__agent_workspace_gate__"


def _current_gate_key() -> str:
    """按当前绑定隔离根区分工作区闸，避免并发隔离任务互挡。"""
    scoped = get_scoped_workspace_root()
    if scoped is not None:
        return f"{_WORKSPACE_GATE_KEY}:{scoped}"
    return _WORKSPACE_GATE_KEY


class _RWLock:
    """简易读写锁：多读 xor 单写。"""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False

    def acquire_read(self) -> None:
        """获取共享读锁。"""
        with self._cond:
            while self._writer:
                self._cond.wait()
            self._readers += 1

    def release_read(self) -> None:
        """释放共享读锁。"""
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self) -> None:
        """获取独占写锁。"""
        with self._cond:
            while self._writer or self._readers > 0:
                self._cond.wait()
            self._writer = True

    def release_write(self) -> None:
        """释放独占写锁。"""
        with self._cond:
            self._writer = False
            self._cond.notify_all()


class PathLockRegistry:
    """
    按规范化路径字符串持有 ``_RWLock``。

    多路径加锁时按 key **排序**后依次获取，避免死锁。
    """

    def __init__(self) -> None:
        self._meta = threading.Lock()
        self._locks: dict[str, _RWLock] = {}

    def _lock_for(self, key: str) -> _RWLock:
        """懒创建并返回某 key 的读写锁。"""
        with self._meta:
            lock = self._locks.get(key)
            if lock is None:
                lock = _RWLock()
                self._locks[key] = lock
            return lock

    @staticmethod
    def _norm_key(path: Path | str) -> str:
        """路径或哨兵 key 规范化。"""
        if isinstance(path, str) and path.startswith("__"):
            return path
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    @contextmanager
    def acquire_read(self, paths: Sequence[Path | str]) -> Iterator[None]:
        """
        对给定路径获取共享读锁（含工作区闸的读侧）。

        多 path 按字符串排序加锁。
        """
        gate_key = _current_gate_key()
        keys = sorted({gate_key, *(self._norm_key(p) for p in paths)})
        locks = [self._lock_for(k) for k in keys]
        for lock in locks:
            lock.acquire_read()
        try:
            yield
        finally:
            for lock in reversed(locks):
                lock.release_read()

    @contextmanager
    def acquire_write(self, paths: Sequence[Path | str]) -> Iterator[None]:
        """
        对文件路径获取写锁；工作区闸仍为读侧（允许多文件写并行，但挡 shell）。

        写 path 独占；闸 key 共享读，使 shell 的闸写锁能挡住 FS。
        """
        path_keys = sorted({self._norm_key(p) for p in paths})
        gate = self._lock_for(_current_gate_key())
        path_locks = [self._lock_for(k) for k in path_keys]
        # 先闸读，再各 path 写（固定顺序：闸 → 排序后的 path）
        gate.acquire_read()
        acquired: list[_RWLock] = []
        try:
            for lock in path_locks:
                lock.acquire_write()
                acquired.append(lock)
            yield
        finally:
            for lock in reversed(acquired):
                lock.release_write()
            gate.release_read()

    @contextmanager
    def acquire_shell(self) -> Iterator[None]:
        """
        shell 独占工作区闸（写锁），期间所有 FS 读/写等待。
        """
        gate = self._lock_for(_current_gate_key())
        gate.acquire_write()
        try:
            yield
        finally:
            gate.release_write()


_REGISTRY = PathLockRegistry()


def path_lock_enabled(settings: Settings | None = None) -> bool:
    """是否启用路径锁（``TOOL_PATH_LOCK``，默认 true）。"""
    s = settings or get_settings()
    return bool(getattr(s, "tool_path_lock", True))


def get_path_lock_registry() -> PathLockRegistry:
    """返回进程内单例注册表（单测可替换模块级 ``_REGISTRY`` 时用）。"""
    return _REGISTRY


@contextmanager
def locked_read(
    paths: Sequence[Path | str],
    *,
    settings: Settings | None = None,
) -> Iterator[None]:
    """读工具入口：开关关则直接放行。"""
    if not path_lock_enabled(settings):
        yield
        return
    with _REGISTRY.acquire_read(paths):
        yield


@contextmanager
def locked_write(
    paths: Sequence[Path | str],
    *,
    settings: Settings | None = None,
) -> Iterator[None]:
    """写工具入口：开关关则直接放行。"""
    if not path_lock_enabled(settings):
        yield
        return
    with _REGISTRY.acquire_write(paths):
        yield


@contextmanager
def locked_shell(*, settings: Settings | None = None) -> Iterator[None]:
    """shell 入口：独占闸。"""
    if not path_lock_enabled(settings):
        yield
        return
    with _REGISTRY.acquire_shell():
        yield
