"""ATTEMPT-HIST H4：取消 → suppress → 续聊投影不含取消轮。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.project import build_model_context
from app.graph.build import build_manus_graph
from app.graph.nodes import route_after_reason
from app.manus import _finish_cancelled_run
from app.runtime import cancel_registry as reg
from app.runtime.persist_run import persist_run_artifacts
from app.tasks.store import reset_task_store_singleton_for_tests
from tests.test_phase1_manus_graph import ScriptedChatModel
from app.tools.local_tools import get_phase1_tools


class _FakeTaskStore:
    """记录 mark_finished。"""

    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def mark_finished(self, tid: str, status: str = "completed") -> None:
        """记录终态。"""
        self.finished.append((tid, status))


def setup_function() -> None:
    """清取消表与 task store 单例。"""
    reg.reset_cancel_registry_for_tests()
    reset_task_store_singleton_for_tests()


def test_cancel_then_surface_filter_end_to_end(tmp_path: Path):
    """取消收尾 → suppress；续聊投影不含取消轮；event log 仍有。"""
    rid_bad = "run-h4-bad"
    rid_good = "run-h4-good"
    last: dict = {
        "messages": [
            HumanMessage(
                content="do something long",
                additional_kwargs={"run_id": rid_bad},
            ),
            AIMessage(content="working"),
            ToolMessage(content="half", tool_call_id="t1", name="echo"),
        ],
        "step": 1,
        "step_logs": ["mid"],
        "suppressed_run_ids": [],
        "run_id": rid_bad,
    }
    store = _FakeTaskStore()
    done = _finish_cancelled_run(
        tid="tid-h4",
        last_values=last,
        user_prompt="do something long",
        persist_event_log=False,
        task_store=store,
        run_id=rid_bad,
    )
    assert done["status"] == "cancelled"
    assert rid_bad in last["suppressed_run_ids"]
    assert store.finished == [("tid-h4", "cancelled")]

    out = persist_run_artifacts(
        thread_id="tid-h4-log",
        user_prompt="do something long",
        result={
            "status": "cancelled",
            "end_reason": "user cancelled",
            "step": 1,
            "step_logs": ["mid"],
        },
        task_store=None,
        run_id=rid_bad,
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_suppressed_run_ids=[rid_bad],
    )
    log_text = Path(out["event_log_path"]).read_text(encoding="utf-8")
    assert "run_end" in log_text

    msgs = list(last["messages"]) + [
        HumanMessage(
            content="please continue differently",
            additional_kwargs={"run_id": rid_good},
        ),
        AIMessage(content="fresh answer"),
    ]
    built = build_model_context(
        msgs,
        max_turns=8,
        summary_enabled=False,
        suppressed_run_ids=list(last["suppressed_run_ids"]),
    )
    blob = " | ".join(str(m.content) for m in built.messages)
    assert "do something long" not in blob
    assert "half" not in blob
    assert "please continue differently" in blob
    assert "fresh answer" in blob


def test_graph_compiles_cancelled_route_to_persist():
    """编译图含 cancelled→persist_run 路由出口。"""
    model = ScriptedChatModel(responses=[AIMessage(content="x")])
    graph = build_manus_graph(model, tools=get_phase1_tools())
    assert "persist_run" in set(graph.get_graph().nodes)
    assert route_after_reason({"status": "cancelled"}) == "persist_run"
