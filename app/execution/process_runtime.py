"""
S1-T4（EXEC-CANCEL）：命令进程运行时 —— 并行消费输出、分段限量、按 ``run_id`` 取消进程树与句柄清理。

核心职责：
1. ``BoundedStreamBuffer``：实时流式接收 ``stdout`` / ``stderr``，严格限制内存占用，
   超限时保留头部上下文 + 最新尾部并写入明确截断标记。
2. ``terminate_process_tree``：跨平台终止整棵进程树（Windows 使用 ``taskkill /PID <pid> /T /F``
   加 ``proc.kill()`` 兜底；POSIX 使用独立进程组 ``os.killpg`` 先 SIGTERM 后 SIGKILL）。
3. ``ProcessRegistry`` / ``cancel_execution_run``：按 ``run_id`` 登记活跃进程与容器清理回调，
   支持预取消、运行中强杀、重复取消幂等安全，以及多 ``run_id`` 并发互不干扰。
4. ``run_managed_process``：基于 ``subprocess.Popen`` + 双后台线程并行读取 ``stdout`` / ``stderr``，
   无论正常完成、超时还是取消，都在 ``finally`` 中确保进程退出、管道句柄关闭、线程回收与注册注销。
"""

from __future__ import annotations

import codecs
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Sequence

from app.execution.types import ExitReason


class BoundedStreamBuffer:
    """
    分段限量流缓冲（线程安全，保留头部 + 最新尾部与明确截断标记）。

    进程高速刷屏时内存占用恒定为 ``O(max_chars)``，不会因无限输出导致 OOM，
    且始终保留最关键的尾部日志供定位报错或验证收尾输出。
    """

    _MIN_LIMIT = 256
    _MARKER_RESERVE = 96

    def __init__(self, max_chars: int = 80_000) -> None:
        self._max_chars = max(self._MIN_LIMIT, int(max_chars))
        self._lock = threading.Lock()
        self._overflowed = False
        self._raw_chunks: list[str] = []
        self._raw_len = 0
        self._head = ""
        self._tail_chunks: deque[str] = deque()
        self._tail_len = 0
        self._dropped_chars = 0
        self._head_budget = min(max(32, self._max_chars // 4), 2000)
        self._tail_budget = max(
            64, self._max_chars - self._head_budget - self._MARKER_RESERVE
        )

    @property
    def max_chars(self) -> int:
        """返回生效的字符上限。"""
        return self._max_chars

    @property
    def truncated(self) -> bool:
        """返回是否已触发分段截断。"""
        with self._lock:
            return self._overflowed

    @property
    def dropped_chars(self) -> int:
        """返回被丢弃的中间字符总数。"""
        with self._lock:
            return self._dropped_chars

    def append(self, chunk: str) -> None:
        """追加一段已解码文本；超限时自动切换为「固定头部 + 滑动尾部窗口」。"""
        if not chunk:
            return
        with self._lock:
            if not self._overflowed:
                if self._raw_len + len(chunk) <= self._max_chars:
                    self._raw_chunks.append(chunk)
                    self._raw_len += len(chunk)
                    return
                # 首次超限：合并已有内容并切分为 head + tail_window
                combined = "".join(self._raw_chunks) + chunk
                self._raw_chunks.clear()
                self._raw_len = 0
                self._overflowed = True
                self._head = combined[: self._head_budget]
                rest = combined[self._head_budget :]
                if len(rest) > self._tail_budget:
                    self._dropped_chars += len(rest) - self._tail_budget
                    tail_keep = rest[-self._tail_budget :]
                else:
                    tail_keep = rest
                if tail_keep:
                    self._tail_chunks.append(tail_keep)
                    self._tail_len = len(tail_keep)
                return

            # 已处于超限模式：仅维护固定预算的滑动尾部
            if len(chunk) >= self._tail_budget:
                self._dropped_chars += self._tail_len + (len(chunk) - self._tail_budget)
                self._tail_chunks.clear()
                keep = chunk[-self._tail_budget :]
                self._tail_chunks.append(keep)
                self._tail_len = len(keep)
                return

            self._tail_chunks.append(chunk)
            self._tail_len += len(chunk)
            while self._tail_len > self._tail_budget and self._tail_chunks:
                excess = self._tail_len - self._tail_budget
                oldest = self._tail_chunks[0]
                if len(oldest) <= excess:
                    self._tail_chunks.popleft()
                    self._tail_len -= len(oldest)
                    self._dropped_chars += len(oldest)
                else:
                    self._tail_chunks[0] = oldest[excess:]
                    self._tail_len -= excess
                    self._dropped_chars += excess

    def render(self) -> tuple[str, bool]:
        """渲染最终输出文本与截断标记；超限时总长度严格受 ``max_chars`` 约束并保留尾部。"""
        with self._lock:
            if not self._overflowed:
                return "".join(self._raw_chunks), False
            tail = "".join(self._tail_chunks)
            marker = (
                f"\n...[truncated {self._dropped_chars} chars; kept tail, "
                f"max_chars={self._max_chars}]...\n"
            )
            # 若极端情况下 head + marker + tail 超出上限，优先保留完整尾部与截断标记
            budget_for_head = self._max_chars - len(marker) - len(tail)
            head = self._head[: max(0, budget_for_head)]
            result = head + marker + tail
            if len(result) > self._max_chars:
                avail_tail = max(0, self._max_chars - len(marker))
                result = marker + tail[-avail_tail:]
            return result, True


def terminate_process_tree(
    proc: subprocess.Popen[bytes],
    *,
    grace_sec: float = 0.4,
) -> None:
    """
    跨平台终止子进程及其派生的全部后代进程（进程树级清理）。

    - Windows：调用 ``taskkill /PID <pid> /T /F`` 递归强杀整棵进程树，再以 ``proc.kill()`` 兜底；
    - POSIX：要求启动时使用 ``start_new_session=True``，向进程组发送 ``SIGTERM`` 宽限后再发 ``SIGKILL``。
    """
    pid = getattr(proc, "pid", None)
    if pid is None:
        return

    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass
        return

    # POSIX: 进程组级 SIGTERM -> 等待 -> SIGKILL
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = None

    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + max(0.05, grace_sec)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.02)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass

    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass


@dataclass(eq=False)
class ActiveProcessHandle:
    """登记在 ``ProcessRegistry`` 中的单个活跃进程/容器句柄。"""

    run_id: str
    proc: subprocess.Popen[bytes]
    container_name: str = ""
    cleanup_fn: Callable[[], None] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _cleanup_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _cleaned: bool = field(default=False, repr=False)

    def run_cleanup_once(self) -> None:
        """幂等执行一次附加资源（如临时容器）清理回调。"""
        if self.cleanup_fn is None:
            return
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
        try:
            self.cleanup_fn()
        except Exception:  # noqa: BLE001
            pass


class ProcessRegistry:
    """
    线程安全的按 ``run_id`` 进程与容器句柄注册表。

    支持：
    - 多个不同 ``run_id`` 并发运行互不干扰；
    - 同一 ``run_id`` 重复取消幂等安全；
    - 预取消状态记录，防止「刚点取消、子进程才启动」的竞态漏杀。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handles: dict[str, set[ActiveProcessHandle]] = {}
        self._cancelled_runs: set[str] = set()

    @staticmethod
    def _norm(run_id: str | None) -> str:
        """规范化 run_id（去首尾空白）。"""
        return (run_id or "").strip()

    def clear_run(self, run_id: str | None) -> None:
        """清除某 ``run_id`` 的预取消标记（新一轮运行开跑前调用）。"""
        key = self._norm(run_id)
        if not key:
            return
        with self._lock:
            self._cancelled_runs.discard(key)

    def is_cancelled(self, run_id: str | None) -> bool:
        """检查该 ``run_id`` 是否已被标记取消（同时兼容 ``app.runtime.cancel_registry``）。"""
        key = self._norm(run_id)
        if not key:
            return False
        with self._lock:
            if key in self._cancelled_runs:
                return True
        try:
            from app.runtime.cancel_registry import is_cancelled as _rt_is_cancelled

            return bool(_rt_is_cancelled(run_id=key))
        except Exception:  # noqa: BLE001
            return False

    def register(self, handle: ActiveProcessHandle) -> bool:
        """
        登记活跃句柄；若该 ``run_id`` 此时已处于取消态，则立即置位 ``handle.cancel_event``。

        返回 ``True`` 表示正常登记，``False`` 表示登记时该 ``run_id`` 已被取消。
        """
        key = self._norm(handle.run_id)
        if not key:
            return True
        with self._lock:
            already_cancelled = key in self._cancelled_runs
            self._handles.setdefault(key, set()).add(handle)
        if not already_cancelled:
            already_cancelled = self.is_cancelled(key)
        if already_cancelled:
            handle.cancel_event.set()
            return False
        return True

    def unregister(self, handle: ActiveProcessHandle) -> None:
        """进程结束后从注册表移除句柄，释放内存引用。"""
        key = self._norm(handle.run_id)
        if not key:
            return
        with self._lock:
            bucket = self._handles.get(key)
            if bucket is not None:
                bucket.discard(handle)
                if not bucket:
                    self._handles.pop(key, None)

    def cancel_run(self, run_id: str | None) -> int:
        """
        按 ``run_id`` 取消全部关联活跃进程树并触发容器清理（幂等、可重复调用）。

        返回本次触发终止的活跃句柄数量；不会影响任何其他 ``run_id``。
        """
        key = self._norm(run_id)
        if not key:
            return 0
        with self._lock:
            self._cancelled_runs.add(key)
            targets = list(self._handles.get(key, ()))

        terminated = 0
        for handle in targets:
            handle.cancel_event.set()
            terminate_process_tree(handle.proc)
            handle.run_cleanup_once()
            terminated += 1
        return terminated

    def active_count(self, run_id: str | None = None) -> int:
        """查询当前活跃句柄总数（或指定 ``run_id`` 的活跃数），供监控与单测断言。"""
        with self._lock:
            if run_id is None:
                return sum(len(s) for s in self._handles.values())
            return len(self._handles.get(self._norm(run_id), ()))

    def reset_for_tests(self) -> None:
        """单测用：尽力清理全部残留进程并清空注册表状态。"""
        with self._lock:
            all_handles = [h for bucket in self._handles.values() for h in bucket]
            self._handles.clear()
            self._cancelled_runs.clear()
        for handle in all_handles:
            handle.cancel_event.set()
            terminate_process_tree(handle.proc)
            handle.run_cleanup_once()


_PROCESS_REGISTRY = ProcessRegistry()


def get_process_registry() -> ProcessRegistry:
    """获取进程内单例 ``ProcessRegistry``。"""
    return _PROCESS_REGISTRY


def cancel_execution_run(run_id: str | None) -> int:
    """对外入口：按 ``run_id`` 强杀对应进程树并清理临时容器（幂等安全）。"""
    return _PROCESS_REGISTRY.cancel_run(run_id)


def clear_execution_cancel(run_id: str | None) -> None:
    """对外入口：清除某 ``run_id`` 的预取消状态。"""
    _PROCESS_REGISTRY.clear_run(run_id)


def is_execution_cancelled(run_id: str | None) -> bool:
    """对外入口：检查某 ``run_id`` 是否已收到取消请求。"""
    return _PROCESS_REGISTRY.is_cancelled(run_id)


def reset_execution_registry_for_tests() -> None:
    """单测辅助：重置进程注册表。"""
    _PROCESS_REGISTRY.reset_for_tests()


@dataclass(frozen=True)
class ManagedProcessResult:
    """``run_managed_process`` 的结构化执行结果。"""

    ok: bool
    exit_code: int
    exit_reason: ExitReason
    timed_out: bool
    cancelled: bool
    stdout: str
    stderr: str
    truncated: bool
    error: str | None = None


def _drain_stream(
    pipe,
    buf: BoundedStreamBuffer,
    chunk_bytes: int = 4096,
) -> None:
    """后台读线程：分块读取二进制管道并增量 UTF-8 解码写入 ``BoundedStreamBuffer``。"""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    try:
        while True:
            data = pipe.read(chunk_bytes)
            if not data:
                break
            text = decoder.decode(data, final=False)
            if text:
                buf.append(text)
        tail = decoder.decode(b"", final=True)
        if tail:
            buf.append(tail)
    except (OSError, ValueError):
        # 取消/超时主动关闭管道句柄后 read 会抛出 OSError/ValueError，视为正常结束
        pass
    finally:
        try:
            pipe.close()
        except Exception:  # noqa: BLE001
            pass


def _close_pipes_safely(proc: subprocess.Popen[bytes]) -> None:
    """尽力关闭子进程所有标准管道句柄，防止文件描述符泄漏或读线程永久阻塞。"""
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass


def run_managed_process(
    args: str | Sequence[str],
    *,
    shell: bool,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_sec: float = 60.0,
    max_output_chars: int = 80_000,
    run_id: str = "",
    container_name: str = "",
    cleanup_fn: Callable[[], None] | None = None,
    poll_interval_sec: float = 0.025,
) -> ManagedProcessResult:
    """
    以受控方式运行子进程：双线程并行消费 ``stdout`` / ``stderr``、分段限量、
    支持超时强杀与按 ``run_id`` 取消整棵进程树，并保证退出后清理容器与句柄。
    """
    rid = (run_id or "").strip()
    if rid and _PROCESS_REGISTRY.is_cancelled(rid):
        return ManagedProcessResult(
            ok=True,
            exit_code=-1,
            exit_reason=ExitReason.CANCELLED,
            timed_out=False,
            cancelled=True,
            stdout="",
            stderr="[cancelled before launch]",
            truncated=False,
            error=None,
        )

    popen_kwargs: dict[str, object] = {
        "shell": shell,
        "cwd": str(cwd) if cwd is not None else None,
        "env": dict(env) if env is not None else None,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(args, **popen_kwargs)  # type: ignore[arg-type]
    except OSError as exc:
        return ManagedProcessResult(
            ok=False,
            exit_code=-1,
            exit_reason=ExitReason.LAUNCH_ERROR,
            timed_out=False,
            cancelled=False,
            stdout="",
            stderr="",
            truncated=False,
            error=f"cannot run command: {exc}",
        )

    out_buf = BoundedStreamBuffer(max_chars=max_output_chars)
    err_buf = BoundedStreamBuffer(max_chars=max_output_chars)
    handle = ActiveProcessHandle(
        run_id=rid,
        proc=proc,
        container_name=container_name,
        cleanup_fn=cleanup_fn,
    )

    t_out = threading.Thread(
        target=_drain_stream,
        args=(proc.stdout, out_buf),
        name=f"exec-stdout-{proc.pid}",
        daemon=True,
    )
    t_err = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr, err_buf),
        name=f"exec-stderr-{proc.pid}",
        daemon=True,
    )
    t_out.start()
    t_err.start()

    registered_ok = _PROCESS_REGISTRY.register(handle)
    start = time.monotonic()
    timed_out = False
    cancelled = not registered_ok
    poll_step = max(0.01, float(poll_interval_sec))

    try:
        if cancelled:
            terminate_process_tree(proc)
            handle.run_cleanup_once()
        else:
            while True:
                if handle.cancel_event.is_set() or (
                    rid and _PROCESS_REGISTRY.is_cancelled(rid)
                ):
                    cancelled = True
                    terminate_process_tree(proc)
                    handle.run_cleanup_once()
                    break
                if proc.poll() is not None:
                    # 防止「取消线程刚杀完进程、主循环恰好读到 poll!=None」的并发竞态
                    if handle.cancel_event.is_set() or (
                        rid and _PROCESS_REGISTRY.is_cancelled(rid)
                    ):
                        cancelled = True
                        handle.run_cleanup_once()
                    break
                if time.monotonic() - start >= timeout_sec:
                    timed_out = True
                    terminate_process_tree(proc)
                    handle.run_cleanup_once()
                    break
                time.sleep(poll_step)
    finally:
        # 无论何种退出路径，均确保进程已收尸、句柄已关闭、读线程已回收、注册表已清理
        if proc.poll() is None:
            terminate_process_tree(proc)
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc)
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass

        # 正常退出的进程先让读线程把最后残留缓冲读完，再兜底关句柄
        if not cancelled and not timed_out:
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            _close_pipes_safely(proc)
        else:
            # 取消/超时后等待短暂收尾，随即强制关闭管道句柄防止残留孙子继承句柄卡住读线程
            t_out.join(timeout=0.3)
            t_err.join(timeout=0.3)
            _close_pipes_safely(proc)
            t_out.join(timeout=1.5)
            t_err.join(timeout=1.5)

        if cancelled or timed_out:
            handle.run_cleanup_once()
        _PROCESS_REGISTRY.unregister(handle)

    stdout_text, out_trunc = out_buf.render()
    stderr_text, err_trunc = err_buf.render()
    truncated = out_trunc or err_trunc

    if cancelled:
        stderr_final = (stderr_text + "\n[cancelled by run_id]").strip()
        return ManagedProcessResult(
            ok=True,
            exit_code=-1,
            exit_reason=ExitReason.CANCELLED,
            timed_out=False,
            cancelled=True,
            stdout=stdout_text,
            stderr=stderr_final,
            truncated=truncated,
            error=None,
        )

    if timed_out:
        stderr_final = (stderr_text + f"\n[timed out after {timeout_sec}s]").strip()
        return ManagedProcessResult(
            ok=True,
            exit_code=-1,
            exit_reason=ExitReason.TIMEOUT,
            timed_out=True,
            cancelled=False,
            stdout=stdout_text,
            stderr=stderr_final,
            truncated=truncated,
            error=None,
        )

    code = int(proc.returncode if proc.returncode is not None else -1)
    reason = ExitReason.COMPLETED if code == 0 else ExitReason.NONZERO_EXIT
    return ManagedProcessResult(
        ok=True,
        exit_code=code,
        exit_reason=reason,
        timed_out=False,
        cancelled=False,
        stdout=stdout_text,
        stderr=stderr_text,
        truncated=truncated,
        error=None,
    )
