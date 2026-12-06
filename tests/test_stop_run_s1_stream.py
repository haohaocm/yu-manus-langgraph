"""STOP-RUN S1：stream 消费循环响应取消旗标。"""

from __future__ import annotations

from app.manus import _consume_graph_stream, _finish_cancelled_run
from app.runtime import cancel_registry as reg


class _FakeTaskStore:
    """记录 mark_finished 调用。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def setup_function() -> None:
    """用例前清空取消表。"""
    reg.reset_cancel_registry_for_tests()


def test_consume_yields_cancelled_between_chunks():
    """第一块 node 后置位，不应再处理后续 updates。"""
    tid = "s1-a"
    reg.clear_cancel(tid)
    last: dict = {}

    def fake_stream():
        yield ("updates", {"query_rewrite": {"status": "running", "step_logs": ["qr"]}})
        reg.request_cancel(tid)
        yield ("updates", {"reason": {"status": "running", "step_logs": ["should-not"]}})

    events = list(_consume_graph_stream(fake_stream(), tid=tid, last_values=last))
    types = [e.get("type") for e in events]
    assert "node" in types
    assert types[-1] == "cancelled"
    assert last.get("step_logs") == ["qr"]
    assert "should-not" not in str(last.get("step_logs"))


def test_consume_cancelled_before_first_chunk():
    """开跑前已取消：首轮即 cancelled，无 node。"""
    tid = "s1-b"
    reg.clear_cancel(tid)
    reg.request_cancel(tid)
    last: dict = {}

    def fake_stream():
        yield ("updates", {"plan_clf": {"status": "running"}})

    events = list(_consume_graph_stream(fake_stream(), tid=tid, last_values=last))
    assert events == [{"type": "cancelled", "thread_id": tid, "task_id": tid}]
    assert last == {}


def test_finish_cancelled_run_status():
    """收尾写入 cancelled，且不依赖完整 summarize。"""
    store = _FakeTaskStore()
    last = {"step": 2, "step_logs": ["a", "b", "c"]}
    done = _finish_cancelled_run(
        tid="s1-c",
        last_values=last,
        user_prompt="hi",
        persist_event_log=False,
        task_store=store,
        run_id="run-s1-c",
    )
    assert done["type"] == "done"
    assert done["status"] == "cancelled"
    assert done.get("cancelled") is True
    assert done.get("run_id") == "run-s1-c"
    assert store.finished == [("s1-c", "cancelled")]
    assert last.get("status") == "cancelled"


def test_consume_respects_run_id_not_stale():
    """取消旧 run_id 时，消费循环按当前 run 不中断。"""
    tid = "s1-d"
    reg.begin_run(tid, "stale")
    reg.begin_run(tid, "live")
    reg.request_cancel(run_id="stale")
    last: dict = {}

    def fake_stream():
        yield ("updates", {"reason": {"status": "running", "step_logs": ["ok"]}})

    events = list(
        _consume_graph_stream(
            fake_stream(), tid=tid, last_values=last, run_id="live"
        )
    )
    assert [e.get("type") for e in events] == ["node"]
    assert last.get("step_logs") == ["ok"]
