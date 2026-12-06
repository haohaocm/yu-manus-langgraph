"""MEM-FACADES F3：RunLogMemory begin / append / flush；HITL 续用缓冲。"""

from __future__ import annotations

from pathlib import Path

from app.context.events import get_run_event_log
from app.context.memories import RunLogMemory
from app.runtime.ingress import prepare_hitl_resume


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def test_begin_append_flush(tmp_path: Path):
    """begin → append → flush 落盘且晋升。"""
    rid = "rid-f3"
    log = RunLogMemory.begin(rid, "prompt-f3")
    log.append("step_note", note="hello")
    assert get_run_event_log(rid) is not None
    out = log.flush_via_persist(
        thread_id="tid-f3",
        user_prompt="prompt-f3",
        result={"status": "completed", "end_reason": "ok", "step": 1, "step_logs": []},
        task_store=_FakeTaskStore(),
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_committed_run_ids=[],
        existing_suppressed_run_ids=[],
    )
    assert rid in out["committed_run_ids"]
    text = Path(out["event_log_path"]).read_text(encoding="utf-8")
    assert "step_note" in text or "run_end" in text
    assert get_run_event_log(rid) is None


def test_second_begin_reuses_buffer():
    """同 run_id 二次 begin 不重建缓冲（HITL）。"""
    rid = "rid-f3-reuse"
    first = RunLogMemory.begin(rid, "first")
    first.append("before_hitl", n=1)
    buf1 = get_run_event_log(rid)
    assert buf1 is not None
    n_before = len(buf1.events)
    second = RunLogMemory.begin(rid, "(hitl resume)")
    buf2 = get_run_event_log(rid)
    assert buf2 is buf1
    assert len(buf2.events) >= n_before + 1
    assert second.run_id == rid
    # 清理，避免污染其它用例
    RunLogMemory(rid).flush_via_persist(
        thread_id="tid-reuse",
        user_prompt="x",
        result={"status": "cancelled", "end_reason": "cleanup", "step": 0, "step_logs": []},
        persist_event_log=False,
        existing_suppressed_run_ids=[],
        existing_committed_run_ids=[],
    )


def test_prepare_hitl_resume_uses_run_log_begin():
    """HITL prepare 走 RunLogMemory.begin，同 id 续用。"""
    rid = "hitl-f3"
    RunLogMemory.begin(rid, "pre")
    got = prepare_hitl_resume("t-hitl-f3", run_id=rid)
    assert got == rid
    assert get_run_event_log(rid) is not None
    RunLogMemory(rid).flush_via_persist(
        thread_id="t-hitl-f3",
        user_prompt="x",
        result={"status": "cancelled", "end_reason": "cleanup", "step": 0, "step_logs": []},
        persist_event_log=False,
    )
