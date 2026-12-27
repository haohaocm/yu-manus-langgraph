"""
S2-T3（IMG-STREAM）：POST SSE 流式请求幂等防重与可查询运行状态注册表。

核心职责：
1. 按客户端提供的 ``idempotency_key``（请求体字段或 ``Idempotency-Key`` 请求头）防重复提交：
   断线重试、双击或网关重发同一幂等键时，直接复用/回放已有运行记录，**绝不二次启动模型**；
2. 持续缓存每轮流式事件摘要与当前状态（``running`` / ``waiting_hitl`` / ``completed`` / ``error``），
   供 ``GET /agent/runs/{run_id}`` 在事件尚未补发前查询实时运行状态；
3. 仅记录轻量附件 ID，不缓存任何图片二进制或 Base64。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class StreamRunRecord:
    """单次流式运行的幂等与状态追踪记录。"""

    run_id: str
    idempotency_key: str = ""
    thread_id: str = ""
    owner_id: str = "local"
    status: str = "running"
    attachment_ids: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    final_answer: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    done_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_status_dict(self) -> dict[str, Any]:
        """转为可查询的运行状态字典（供 GET /agent/runs/{run_id} 与断线恢复界面）。"""
        last_type = str(self.events[-1].get("type") or "") if self.events else ""
        return {
            "run_id": self.run_id,
            "idempotency_key": self.idempotency_key,
            "thread_id": self.thread_id,
            "owner_id": self.owner_id,
            "status": self.status,
            "attachment_ids": list(self.attachment_ids),
            "event_count": len(self.events),
            "last_event_type": last_type,
            "final_answer": self.final_answer,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class StreamRunRegistry:
    """线程安全的流式运行幂等键与状态缓存表。"""

    def __init__(self, *, max_records: int = 512) -> None:
        self._lock = threading.RLock()
        self._max_records = max(32, int(max_records))
        self._by_run_id: dict[str, StreamRunRecord] = {}
        self._by_idem: dict[str, str] = {}

    def acquire(
        self,
        *,
        idempotency_key: str | None = None,
        owner_id: str = "local",
        attachment_ids: list[str] | None = None,
    ) -> tuple[StreamRunRecord, bool]:
        """
        申请启动一次流式运行；若 ``idempotency_key`` 已登记则返回 ``(已有记录, True)`` 防止重复推理。
        """
        key = (idempotency_key or "").strip()
        owner = (owner_id or "local").strip() or "local"
        scoped_key = f"{owner}:{key}" if key else ""

        with self._lock:
            if scoped_key and scoped_key in self._by_idem:
                existing_id = self._by_idem[scoped_key]
                existing = self._by_run_id.get(existing_id)
                if existing is not None:
                    return existing, True

            # 简单淘汰最旧已完成记录，防止长跑内存无限增长
            if len(self._by_run_id) >= self._max_records:
                finished = sorted(
                    (r for r in self._by_run_id.values() if r.done_event.is_set()),
                    key=lambda r: r.updated_at,
                )
                for old in finished[: max(1, self._max_records // 8)]:
                    self._by_run_id.pop(old.run_id, None)
                    if old.idempotency_key:
                        self._by_idem.pop(f"{old.owner_id}:{old.idempotency_key}", None)

            rid = str(uuid.uuid4())
            rec = StreamRunRecord(
                run_id=rid,
                idempotency_key=key,
                owner_id=owner,
                status="running",
                attachment_ids=list(attachment_ids or []),
            )
            self._by_run_id[rid] = rec
            if scoped_key:
                self._by_idem[scoped_key] = rid
            return rec, False

    def record_event(self, run_id: str, ev: dict[str, Any]) -> None:
        """向指定运行记录追加一条 SSE 事件并更新状态摘要。"""
        with self._lock:
            rec = self._by_run_id.get(run_id)
            if rec is None:
                return
            rec.events.append(dict(ev))
            rec.updated_at = time.time()
            if ev.get("thread_id"):
                rec.thread_id = str(ev["thread_id"])
            if ev.get("attachment_ids"):
                rec.attachment_ids = list(ev["attachment_ids"])
            etype = str(ev.get("type") or "")
            if etype == "hitl_required":
                rec.status = "waiting_hitl"
            elif etype == "done":
                rec.status = str(ev.get("status") or "completed")
                rec.final_answer = str(ev.get("answer") or ev.get("final_answer") or "")
            elif etype == "error":
                rec.status = "error"
                rec.error = str(ev.get("error") or "")

    def mark_finished(self, run_id: str, *, status: str | None = None, error: str = "") -> None:
        """标记流式运行结束并唤醒可能等待的重复回放连接。"""
        with self._lock:
            rec = self._by_run_id.get(run_id)
            if rec is None:
                return
            if status:
                rec.status = status
            elif rec.status == "running":
                rec.status = "completed"
            if error:
                rec.error = error
            rec.updated_at = time.time()
            rec.done_event.set()

    def get_by_run_id(self, run_id: str) -> StreamRunRecord | None:
        """按 run_id 查询流式运行状态记录。"""
        with self._lock:
            return self._by_run_id.get((run_id or "").strip())

    def get_by_idempotency_key(
        self, idempotency_key: str, *, owner_id: str = "local"
    ) -> StreamRunRecord | None:
        """按归属与幂等键查询已有流式运行记录。"""
        key = (idempotency_key or "").strip()
        if not key:
            return None
        owner = (owner_id or "local").strip() or "local"
        with self._lock:
            rid = self._by_idem.get(f"{owner}:{key}")
            return self._by_run_id.get(rid) if rid else None

    def snapshot_events(self, run_id: str) -> tuple[list[dict[str, Any]], str]:
        """拷贝当前已缓存事件列表与状态，供重复提交安全回放。"""
        with self._lock:
            rec = self._by_run_id.get(run_id)
            if rec is None:
                return [], "unknown"
            return [dict(e) for e in rec.events], rec.status

    def reset_for_tests(self) -> None:
        """单测辅助：清空幂等与状态缓存表。"""
        with self._lock:
            self._by_run_id.clear()
            self._by_idem.clear()


_STREAM_RUNS = StreamRunRegistry()


def get_stream_run_registry() -> StreamRunRegistry:
    """获取进程内单例 ``StreamRunRegistry``。"""
    return _STREAM_RUNS


def reset_stream_run_registry_for_tests() -> None:
    """单测用：重置流式运行幂等表。"""
    _STREAM_RUNS.reset_for_tests()
