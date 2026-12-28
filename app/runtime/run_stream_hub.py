"""
S4-T1（RUN-RESUME）：分离「创建运行」与「按游标订阅事件」，支持断线续传与游标过期快照。

核心机制：
1. ``create_run(...)``：按 ``(owner_id, idempotency_key)`` 幂等创建运行（图文请求统一接入），
   在后台线程消费 ``iter_manus_events``，**先写入 SQLite ``RunEventStore`` 再唤醒订阅者**；
   重复请求/多次刷新绝不二次启动模型或工具。
2. ``iter_events(run_id, after_seq=...)``：从持久化 SQLite 精确续发 ``seq > after_seq`` 的全部事件，
   并在运行尚未结束时实时等待新落盘事件；断线重连后通过 ``after_seq`` 或 ``Last-Event-ID``
   无缝从下一条继续。
3. **游标过期保护**：当请求游标落后于 ``min_retained_seq - 1`` 时，明确先推送一条
   ``cursor_expired`` 事件（附最新状态快照与提示文案），避免静默丢消息或重复执行。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

from app.config import Settings, get_settings
from app.multimodal.contracts import AttachmentAccessError, get_attachment_registry
from app.runtime.run_events import (
    PersistedRunEvent,
    RunEventStore,
    get_run_event_store,
)


class RunStreamHub:
    """将后台运行执行器与 SQLite 持久化事件流解耦的订阅中枢。"""

    def __init__(
        self,
        store: RunEventStore | None = None,
        *,
        event_producer: Callable[..., Iterator[dict[str, Any]]] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._store = store
        self._producer = event_producer
        self._settings = settings
        self._lock = threading.RLock()
        self._conds: dict[str, threading.Condition] = {}
        self._active_threads: dict[str, threading.Thread] = {}

    @property
    def store(self) -> RunEventStore:
        """延迟获取默认 ``RunEventStore``，便于测试重置单例。"""
        return self._store if self._store is not None else get_run_event_store(self._settings)

    def _cond_for(self, run_id: str) -> threading.Condition:
        with self._lock:
            cond = self._conds.get(run_id)
            if cond is None:
                cond = threading.Condition(threading.Lock())
                self._conds[run_id] = cond
            return cond

    def _notify(self, run_id: str) -> None:
        cond = self._cond_for(run_id)
        with cond:
            cond.notify_all()

    def _get_producer(self) -> Callable[..., Iterator[dict[str, Any]]]:
        if self._producer is not None:
            return self._producer
        from app.manus import iter_manus_events

        return iter_manus_events

    def create_run(
        self,
        *,
        message: str = "",
        attachment_ids: list[str] | None = None,
        thread_id: str | None = None,
        owner_id: str = "local",
        idempotency_key: str | None = None,
        max_steps: int = 12,
        difficulty: str | None = None,
        validate_attachments: bool = True,
    ) -> tuple[dict[str, Any], bool]:
        """
        创建后台运行或按幂等键复用已有运行。

        返回 ``(run_record_dict, created)``：
        - ``created=True``：新启动后台线程运行（事件先写 SQLite 再通知订阅者）；
        - ``created=False``：命中幂等键，直接返回既有运行元数据，不触发二次执行。
        """
        owner = (owner_id or "local").strip() or "local"
        idem = (idempotency_key or "").strip()
        att_ids = list(attachment_ids or [])

        if idem:
            existing = self.store.find_run_by_idempotency(idem, owner_id=owner)
            if existing is not None:
                return self.store.get_run(existing["run_id"]) or existing, False

        if validate_attachments and att_ids:
            att_reg = get_attachment_registry()
            for aid in att_ids:
                att_reg.get(aid, owner_id=owner)

        run_id = str(uuid.uuid4())
        tid = (thread_id or "").strip() or str(uuid.uuid4())
        rec = self.store.ensure_run(
            run_id,
            thread_id=tid,
            owner_id=owner,
            idempotency_key=idem,
            attachment_ids=att_ids,
            status="running",
        )

        producer = self._get_producer()

        def _bg_worker() -> None:
            step_idx = 0
            try:
                for ev in producer(
                    message,
                    max_steps=max_steps,
                    thread_id=tid,
                    persist_event_log=True,
                    difficulty=difficulty,
                    attachment_ids=att_ids,
                    owner_id=owner,
                    run_id=run_id,
                ):
                    etype = str(ev.get("type") or "event")
                    if etype in {"node", "tool", "model", "approval", "verification"}:
                        step_idx += 1
                    step_id = str(ev.get("step_id") or f"step_{step_idx}")
                    self.store.append_event(
                        run_id,
                        etype,
                        step_id=step_id,
                        payload=dict(ev),
                        summary=str(ev.get("summary") or ev.get("node") or etype),
                        duration_ms=float(ev.get("duration_ms") or 0.0),
                        cost_cny=float(ev.get("cost_cny") or 0.0),
                        price_source=str(ev.get("price_source") or "unknown"),
                        tokens_in=int(ev.get("tokens_in") or 0),
                        tokens_out=int(ev.get("tokens_out") or 0),
                        model_tier=str(ev.get("model_tier") or ev.get("difficulty") or ""),
                        model_name=str(ev.get("model_name") or ""),
                        thread_id=str(ev.get("thread_id") or tid),
                        on_persisted=lambda _e: self._notify(run_id),
                    )
                # 兜底终态：若底层生成器自然结束但未产出 done/error/cancelled，补一条 done
                self.store.append_event(
                    run_id,
                    "done",
                    step_id=f"step_{step_idx}",
                    payload={"type": "done", "status": "completed", "thread_id": tid, "run_id": run_id},
                    summary="completed",
                    thread_id=tid,
                    on_persisted=lambda _e: self._notify(run_id),
                )
            except (AttachmentAccessError, Exception) as exc:  # noqa: BLE001
                self.store.append_event(
                    run_id,
                    "error",
                    step_id=f"step_{step_idx}",
                    payload={"type": "error", "error": str(exc), "run_id": run_id, "thread_id": tid},
                    summary=f"error: {exc}",
                    thread_id=tid,
                    on_persisted=lambda _e: self._notify(run_id),
                )
            finally:
                self._notify(run_id)
                with self._lock:
                    self._active_threads.pop(run_id, None)

        th = threading.Thread(target=_bg_worker, name=f"run-{run_id[:8]}", daemon=True)
        with self._lock:
            self._active_threads[run_id] = th
        th.start()
        return self.store.get_run(run_id) or rec, True

    def wait_run_finished(self, run_id: str, timeout_sec: float = 10.0) -> bool:
        """等待后台运行线程结束（单测与同步收敛辅助）。"""
        with self._lock:
            th = self._active_threads.get(run_id)
        if th is not None:
            th.join(timeout=timeout_sec)
            return not th.is_alive()
        rec = self.store.get_run(run_id)
        return bool(rec and rec.get("terminal_seq") is not None)

    def iter_subscribed_events(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        wait_timeout_sec: float = 15.0,
        max_events: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """
        从 ``after_seq`` 之后续传并实时订阅指定运行的全部事件。

        - 若游标已过期（``after_seq < min_retained_seq - 1``），先输出 ``cursor_expired`` 快照事件；
        - 按严格递增 ``seq`` 输出，不重复、不遗漏；
        - 到达终态且已追平 ``last_seq`` 时优雅结束。
        """
        rec = self.store.get_run(run_id)
        if rec is None:
            raise KeyError(f"run not found: {run_id}")

        cursor = max(0, int(after_seq))
        min_retained = int(rec.get("min_retained_seq") or 1)
        emitted = 0

        if cursor < min_retained - 1:
            expired_ev = {
                "type": "cursor_expired",
                "run_id": run_id,
                "requested_after_seq": cursor,
                "min_retained_seq": min_retained,
                "last_seq": int(rec.get("last_seq") or 0),
                "status": str(rec.get("status") or "unknown"),
                "verification_state": str(rec.get("verification_state") or "unverified"),
                "thread_id": str(rec.get("thread_id") or ""),
                "attachment_ids": list(rec.get("attachment_ids") or []),
                "final_answer_summary": str(rec.get("final_answer_summary") or ""),
                "error": str(rec.get("error") or ""),
                "hint": (
                    f"请求游标 after_seq={cursor} 已早于保留窗口起点 min_retained_seq={min_retained}，"
                    "已返回当前运行状态快照，请从保留窗口起点或状态快照继续。"
                ),
            }
            yield expired_ev
            emitted += 1
            if max_events is not None and emitted >= max_events:
                return
            cursor = min_retained - 1

        cond = self._cond_for(run_id)
        deadline = time.monotonic() + max(0.5, float(wait_timeout_sec))

        while True:
            batch: list[PersistedRunEvent] = self.store.list_events(run_id, after_seq=cursor)
            for ev in batch:
                cursor = ev.seq
                yield ev.to_sse_dict()
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return
                if ev.is_terminal:
                    return

            latest = self.store.get_run(run_id)
            if latest is None:
                return
            is_done = (
                latest.get("terminal_seq") is not None
                or str(latest.get("status") or "") in {"completed", "error", "cancelled", "abandoned", "budget_exceeded"}
            )
            if is_done and cursor >= int(latest.get("last_seq") or 0):
                return

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            with cond:
                cond.wait(timeout=min(0.25, remaining))


_DEFAULT_HUB_LOCK = threading.Lock()
_DEFAULT_HUB: RunStreamHub | None = None


def get_run_stream_hub(settings: Settings | None = None) -> RunStreamHub:
    """获取进程内默认 ``RunStreamHub`` 单例。"""
    global _DEFAULT_HUB
    with _DEFAULT_HUB_LOCK:
        if _DEFAULT_HUB is None:
            _DEFAULT_HUB = RunStreamHub(settings=settings)
        return _DEFAULT_HUB


def reset_run_stream_hub_for_tests() -> None:
    """单测用：重置默认 ``RunStreamHub`` 单例。"""
    global _DEFAULT_HUB
    with _DEFAULT_HUB_LOCK:
        _DEFAULT_HUB = None
