"""ATTEMPT-HIST H2：取消收尾写 suppress；成功路径不增本 run。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import HumanMessage

from app.graph.checkpointing import thread_config
from app.graph.nodes import (
    make_persist_run_node,
    route_after_reason,
    route_after_tools,
    route_after_verify_task,
)
from app.manus import _finish_cancelled_run
from app.runtime.persist_run import append_suppressed_run_id, persist_run_artifacts
from app.runtime import cancel_registry as reg


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def setup_function() -> None:
    """用例前清空取消表。"""
    reg.reset_cancel_registry_for_tests()


def test_append_suppressed_run_id_idempotent():
    """重复 append 同一 run_id 不膨胀。"""
    once = append_suppressed_run_id([], "r1")
    twice = append_suppressed_run_id(once, "r1")
    assert once == ["r1"]
    assert twice == ["r1"]
    assert append_suppressed_run_id(["a"], "b") == ["a", "b"]


def test_persist_cancelled_returns_suppressed(tmp_path: Path):
    """cancelled 落盘后返回含本 run 的 suppress，且 event log 仍有。"""
    store = _FakeTaskStore()
    out = persist_run_artifacts(
        thread_id="tid-h2c",
        user_prompt="stop me",
        result={
            "status": "cancelled",
            "end_reason": "user cancelled",
            "step": 1,
            "step_logs": ["a"],
        },
        task_store=store,
        run_id="run-cancel-1",
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_suppressed_run_ids=[],
    )
    assert out["status"] == "cancelled"
    assert "run-cancel-1" in out["suppressed_run_ids"]
    assert store.finished == [("tid-h2c", "cancelled")]
    path = Path(out["event_log_path"])
    assert path.is_file()
    assert "run_end" in path.read_text(encoding="utf-8")


def test_persist_completed_does_not_suppress():
    """成功路径不把本 run 写入 suppress。"""
    out = persist_run_artifacts(
        thread_id="tid-h2ok",
        user_prompt="ok",
        result={"status": "completed", "end_reason": "ok", "step": 1, "step_logs": []},
        task_store=_FakeTaskStore(),
        run_id="run-ok-1",
        persist_event_log=False,
        existing_suppressed_run_ids=["old"],
    )
    assert out["suppressed_run_ids"] == ["old"]
    assert "run-ok-1" not in out["suppressed_run_ids"]


def test_persist_run_node_cancelled_writes_suppress(tmp_path: Path, monkeypatch):
    """图内 persist_run 在 cancelled 时返回 suppressed_run_ids。"""
    monkeypatch.setattr(
        "app.runtime.persist_run.schedule_flush_events",
        lambda *a, **k: None,
    )
    node = make_persist_run_node(persist_event_log=False)
    state = {
        "messages": [HumanMessage(content="q")],
        "status": "cancelled",
        "end_reason": "user cancelled",
        "step": 1,
        "step_logs": ["x"],
        "final_answer": "",
        "run_id": "node-c1",
        "persist_run_done": False,
        "suppressed_run_ids": [],
    }
    cfg = thread_config(
        "tid-node-c",
        run_id="node-c1",
        checkpoint_path=str(tmp_path / "t.sqlite"),
    )
    out = node(state, cfg)
    assert out.get("persist_run_done") is True
    assert "node-c1" in (out.get("suppressed_run_ids") or [])


def test_persist_run_node_completed_no_suppress_key(tmp_path: Path, monkeypatch):
    """成功节点不返回 suppressed_run_ids 键（避免覆盖名单）。"""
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
        "final_answer": "ans",
        "run_id": "node-ok",
        "persist_run_done": False,
        "suppressed_run_ids": ["keep-me"],
    }
    cfg = thread_config("tid-ok", run_id="node-ok")
    out = node(state, cfg)
    assert out.get("persist_run_done") is True
    assert "suppressed_run_ids" not in out


def test_finish_cancelled_run_sets_suppressed():
    """manus 取消兜底：last_values 含本 run suppress。"""
    store = _FakeTaskStore()
    last = {
        "step": 2,
        "step_logs": ["a", "b"],
        "suppressed_run_ids": [],
        "run_id": "run-fin-1",
    }
    done = _finish_cancelled_run(
        tid="tid-fin",
        last_values=last,
        user_prompt="hi",
        persist_event_log=False,
        task_store=store,
        run_id="run-fin-1",
    )
    assert done["status"] == "cancelled"
    assert "run-fin-1" in done["suppressed_run_ids"]
    assert "run-fin-1" in last["suppressed_run_ids"]
    assert last.get("persist_run_done") is True


def test_routes_cancelled_to_persist_run():
    """cancelled 状态从 reason/tools/verify 直达 persist_run。"""
    st = {"status": "cancelled"}
    assert route_after_reason(st) == "persist_run"
    assert route_after_tools(st) == "persist_run"
    assert route_after_verify_task(st) == "persist_run"
