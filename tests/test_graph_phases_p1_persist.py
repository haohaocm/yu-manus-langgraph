"""GRAPH-PHASES P1：persist_run_artifacts 统一落盘。"""

from __future__ import annotations

from pathlib import Path

from app.runtime.persist_run import persist_run_artifacts


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def test_persist_writes_event_log_and_marks_task(tmp_path: Path):
    """同步落盘 jsonl，且 task_store 收到终态；run_id 与入参一致。"""
    store = _FakeTaskStore()
    rid = "persist-p1-run"
    out = persist_run_artifacts(
        thread_id="tid-p1",
        user_prompt="hello persist",
        result={
            "status": "completed",
            "end_reason": "ok",
            "step": 2,
            "step_logs": ["a", "b"],
            "final_answer": "done",
        },
        task_store=store,
        run_id=rid,
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
    )
    assert out["run_id"] == rid
    assert out["status"] == "completed"
    assert store.finished == [("tid-p1", "completed")]
    path = Path(out["event_log_path"])
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "hello persist" in text
    assert "run_end" in text
    assert any(e.get("type") == "step_log" for e in out["event_snapshot"])


def test_persist_cancelled_status():
    """取消终态写入 task_store。"""
    store = _FakeTaskStore()
    out = persist_run_artifacts(
        thread_id="tid-c",
        user_prompt="x",
        result={"status": "cancelled", "end_reason": "user cancelled", "step": 0, "step_logs": []},
        task_store=store,
        run_id="c1",
        persist_event_log=False,
    )
    assert store.finished == [("tid-c", "cancelled")]
    assert out["run_id"] == "c1"
    assert "c1" in out.get("suppressed_run_ids", [])


def test_persist_run_module_documents_legacy_sites():
    """模块头记录原 manus 落点，供 P2 删除双写对照。"""
    from app.runtime import persist_run as mod

    doc = mod.__doc__ or ""
    assert "run_manus" in doc
    assert "iter_manus_events" in doc
    assert "_finish_cancelled_run" in doc
    assert "iter_manus_hitl_resume" in doc
