"""MEM-LAYERS M2：结束收尾晋升 committed；取消不晋升。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import HumanMessage

from app.context.surface import filter_surface_messages
from app.graph.checkpointing import thread_config
from app.graph.nodes import make_persist_run_node
from app.runtime.persist_run import persist_run_artifacts


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def test_persist_completed_promotes_committed(tmp_path: Path):
    """正常结束：本 run 进入 committed，不进 suppressed。"""
    out = persist_run_artifacts(
        thread_id="tid-m2ok",
        user_prompt="ok",
        result={"status": "completed", "end_reason": "ok", "step": 1, "step_logs": []},
        task_store=_FakeTaskStore(),
        run_id="run-ok",
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_committed_run_ids=[],
        existing_suppressed_run_ids=[],
    )
    assert "run-ok" in out["committed_run_ids"]
    assert "run-ok" not in out["suppressed_run_ids"]
    assert "run_end" in Path(out["event_log_path"]).read_text(encoding="utf-8")


def test_persist_cancelled_suppresses_not_commit():
    """取消：进 suppressed，不进 committed。"""
    out = persist_run_artifacts(
        thread_id="tid-m2c",
        user_prompt="x",
        result={"status": "cancelled", "end_reason": "user cancelled", "step": 0, "step_logs": []},
        task_store=_FakeTaskStore(),
        run_id="run-bad",
        persist_event_log=False,
        existing_committed_run_ids=["keep"],
        existing_suppressed_run_ids=[],
    )
    assert "run-bad" in out["suppressed_run_ids"]
    assert "run-bad" not in out["committed_run_ids"]
    assert out["committed_run_ids"] == ["keep"]


def test_persist_node_completed_returns_committed(tmp_path: Path, monkeypatch):
    """图内节点正常结束返回 committed_run_ids。"""
    monkeypatch.setattr(
        "app.runtime.persist_run.schedule_flush_events",
        lambda *a, **k: None,
    )
    node = make_persist_run_node(persist_event_log=False)
    state = {
        "messages": [HumanMessage(content="q")],
        "status": "completed",
        "end_reason": "ok",
        "step": 1,
        "step_logs": [],
        "final_answer": "a",
        "run_id": "node-ok",
        "persist_run_done": False,
        "committed_run_ids": [],
        "suppressed_run_ids": [],
    }
    out = node(state, thread_config("tid", run_id="node-ok"))
    assert out.get("persist_run_done") is True
    assert "node-ok" in (out.get("committed_run_ids") or [])
    assert "suppressed_run_ids" not in out


def test_surface_after_promote_shows_committed():
    """晋升后表面可见；未提交旧轮不可见。"""
    msgs = [
        HumanMessage(content="old", additional_kwargs={"run_id": "r0"}),
        HumanMessage(content="done", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="now", additional_kwargs={"run_id": "r2"}),
    ]
    out = filter_surface_messages(
        msgs,
        [],
        committed_run_ids=["r1"],
        current_run_id="r2",
    )
    texts = [m.content for m in out]
    assert texts == ["done", "now"]
    assert "old" not in texts
