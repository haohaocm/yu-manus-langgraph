"""
按 run_id 登记协作取消旗标；thread_id 指向「当前活跃 run」。

单进程内存实现：Stop API 置位，stream / 节点间循环查询；不是 OS kill。
兼容旧调用：仅传 thread_id 时，取消/查询该 thread 的当前活跃 run
（无活跃绑定时回退用 thread_id 自身作键）。
"""

from __future__ import annotations

import threading

# run_id → Event；set 表示该轮已被请求取消
_flags: dict[str, threading.Event] = {}
# thread_id → 当前活跃 run_id
_active_run: dict[str, str] = {}
_lock = threading.Lock()


def _norm(value: str | None) -> str:
    """去掉首尾空白；None 当空串。"""
    return (value or "").strip()


def begin_run(thread_id: str, run_id: str) -> None:
    """
    开跑登记：把 run_id 绑到 thread 的当前活跃轮，并清除该 run 的取消态。

    同 thread 再次 begin_run 会切换活跃 run；旧 run_id 的旗标仍保留，
    但 is_cancelled(thread_id=…) 只看新活跃轮。
    """
    tid = _norm(thread_id)
    rid = _norm(run_id)
    if not tid or not rid:
        return
    with _lock:
        _flags[rid] = threading.Event()
        _active_run[tid] = rid
    try:
        from app.execution.process_runtime import clear_execution_cancel

        clear_execution_cancel(rid)
    except Exception:  # noqa: BLE001
        pass


def clear_cancel(thread_id: str, run_id: str | None = None) -> None:
    """
    开跑或重跑前清除取消旗标。

    提供 run_id 时等价 begin_run；未提供时用 thread_id 自身作 run 键（兼容旧单测/调用）。
    """
    tid = _norm(thread_id)
    if not tid:
        return
    rid = _norm(run_id) if run_id is not None else tid
    if not rid:
        rid = tid
    begin_run(tid, rid)


def active_run_id(thread_id: str) -> str | None:
    """返回该 thread 当前活跃 run_id；无登记则 None。"""
    tid = _norm(thread_id)
    if not tid:
        return None
    with _lock:
        return _active_run.get(tid)


def _resolve_run_key(thread_id: str = "", run_id: str | None = None) -> str | None:
    """
    解析要操作的 run 键：优先显式 run_id，否则取 thread 活跃 run，再否则用 thread_id。
    """
    rid = _norm(run_id) if run_id is not None else ""
    if rid:
        return rid
    tid = _norm(thread_id)
    if not tid:
        return None
    with _lock:
        return _active_run.get(tid) or tid


def request_cancel(thread_id: str = "", *, run_id: str | None = None) -> bool:
    """
    请求取消某一轮运行。

    - 传 run_id：只置该 run 旗标（可与 thread_id 同时传，便于日志）。
    - 只传 thread_id：取消该 thread 当前活跃 run；尚无登记时用 thread_id 作键并立即 set。
    返回 True 表示已置位；键无效则 False。
    """
    key = _resolve_run_key(thread_id, run_id)
    if not key:
        return False
    with _lock:
        ev = _flags.get(key)
        if ev is None:
            ev = threading.Event()
            _flags[key] = ev
        tid = _norm(thread_id)
        # 仅 thread 取消且尚无活跃绑定时，挂上占位活跃，便于随后 is_cancelled(tid)
        if tid and tid not in _active_run and _norm(run_id) == "":
            _active_run[tid] = key
        ev.set()
    # S1-T4：联动强杀该 run_id 名下正在运行的命令进程树与临时容器（不影响其他 run_id）
    try:
        from app.execution.process_runtime import cancel_execution_run

        cancel_execution_run(key)
    except Exception:  # noqa: BLE001
        pass
    return True


def is_cancelled(thread_id: str = "", *, run_id: str | None = None) -> bool:
    """
    查询是否已请求取消。

    优先 run_id；否则查 thread 当前活跃 run（无则查 thread_id 键）。无记录视为未取消。
    """
    key = _resolve_run_key(thread_id, run_id)
    if not key:
        return False
    with _lock:
        ev = _flags.get(key)
        if ev is None:
            return False
        return ev.is_set()


def reset_cancel_registry_for_tests() -> None:
    """测试用：清空全部取消旗标与活跃绑定，避免用例互相污染。"""
    with _lock:
        _flags.clear()
        _active_run.clear()
    try:
        from app.execution.process_runtime import reset_execution_registry_for_tests

        reset_execution_registry_for_tests()
    except Exception:  # noqa: BLE001
        pass
