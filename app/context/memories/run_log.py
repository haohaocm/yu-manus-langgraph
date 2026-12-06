"""运行日志门面：过程缓冲 + 结束 flush（委托 EventLog / persist_run）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from app.context.events import (
    EventLog,
    append_run_event,
    begin_run_event_log,
    get_run_event_log,
    mirror_step_logs,
)


class RunLogMemory:
    """
    本轮审计日志生命周期：begin → 追加 → 结束经 persist flush。

    HITL 同 ``run_id`` 再次 ``begin`` 时若缓冲仍在则续用，不重建。
    """

    def __init__(self, run_id: str = "") -> None:
        """绑定本轮 ``run_id``。"""
        self._run_id = (run_id or "").strip()

    @property
    def run_id(self) -> str:
        """当前绑定的运行身份。"""
        return self._run_id

    @classmethod
    def begin(cls, run_id: str, prompt: str = "") -> RunLogMemory:
        """
        开跑或续用本轮 EventLog 缓冲。

        已有缓冲则只追加 ``hitl_resume``/续用标记，不 ``begin_run_event_log`` 重建。
        """
        rid = (run_id or "").strip()
        inst = cls(rid)
        if not rid:
            return inst
        existing = get_run_event_log(rid)
        if existing is None:
            begin_run_event_log(rid, prompt or "")
        else:
            append_run_event(rid, "run_log_begin_reuse", prompt=prompt or "")
        return inst

    def append(self, event_type: str, **payload: Any) -> None:
        """向本轮缓冲追加一条事件。"""
        if not self._run_id:
            return
        append_run_event(self._run_id, event_type, **payload)

    def mirror_step_logs(self, step_logs: Sequence[str] | None) -> None:
        """把 state.step_logs 增量镜像进缓冲。"""
        if not self._run_id:
            return
        mirror_step_logs(self._run_id, step_logs)

    def get_buffer(self) -> EventLog | None:
        """返回本轮内存 EventLog；无则 None。"""
        if not self._run_id:
            return None
        return get_run_event_log(self._run_id)

    def flush_via_persist(self, **persist_kwargs: Any) -> dict[str, Any]:
        """
        结束落盘：委托 ``persist_run_artifacts``。

        若未显式传 ``run_id``，使用本实例绑定的 id。
        """
        from app.runtime.persist_run import persist_run_artifacts

        if "run_id" not in persist_kwargs or not str(
            persist_kwargs.get("run_id") or ""
        ).strip():
            persist_kwargs["run_id"] = self._run_id
        return persist_run_artifacts(**persist_kwargs)
