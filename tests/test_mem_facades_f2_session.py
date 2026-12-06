"""MEM-FACADES F2：SessionMemory 晋升 / 抑制 / 表面查询。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import HumanMessage

from app.context.memories import SessionMemory
from app.runtime.persist_run import persist_run_artifacts


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def test_promote_then_surface_visible():
    """promote 后 surface 可见已提交轮；未提交旧轮不可见。"""
    msgs = [
        HumanMessage(content="old", additional_kwargs={"run_id": "r0"}),
        HumanMessage(content="done", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="now", additional_kwargs={"run_id": "r2"}),
    ]
    session = SessionMemory(messages=msgs, committed_run_ids=[], commit_mode=True)
    session.promote("r1")
    texts = [m.content for m in session.surface_messages(current_run_id="r2")]
    assert texts == ["done", "now"]


def test_suppress_hides_from_surface():
    """suppress 后该轮不进表面。"""
    msgs = [
        HumanMessage(content="ok", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="bad", additional_kwargs={"run_id": "r-bad"}),
        HumanMessage(content="now", additional_kwargs={"run_id": "r2"}),
    ]
    session = (
        SessionMemory(messages=msgs, committed_run_ids=["r1"], commit_mode=True)
        .suppress("r-bad")
    )
    texts = [m.content for m in session.surface_messages(current_run_id="r2")]
    assert "bad" not in texts
    assert "ok" in texts
    assert "now" in texts


def test_persist_completed_goes_through_session_promote(tmp_path: Path):
    """正常结束经 SessionMemory.promote 写入 committed。"""
    out = persist_run_artifacts(
        thread_id="tid-f2ok",
        user_prompt="ok",
        result={"status": "completed", "end_reason": "ok", "step": 1, "step_logs": []},
        task_store=_FakeTaskStore(),
        run_id="run-f2ok",
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_committed_run_ids=[],
        existing_suppressed_run_ids=[],
    )
    assert "run-f2ok" in out["committed_run_ids"]
    assert "run-f2ok" not in out["suppressed_run_ids"]


def test_from_state_legacy_without_committed_key():
    """旧线程无 committed 键：commit_mode=False，仅 suppress 过滤。"""
    msgs = [
        HumanMessage(content="a", additional_kwargs={"run_id": "r1"}),
        HumanMessage(content="b", additional_kwargs={"run_id": "r2"}),
    ]
    session = SessionMemory.from_state(
        {"messages": msgs, "suppressed_run_ids": ["r1"]}
    )
    texts = [m.content for m in session.surface_messages()]
    assert texts == ["b"]
    patch = session.as_state_patch()
    assert "committed_run_ids" not in patch
