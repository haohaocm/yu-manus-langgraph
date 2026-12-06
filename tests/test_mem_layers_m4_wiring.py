"""MEM-LAYERS M4：成功晋升 / 取消不晋升 接线回归。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from app.context.project import build_model_context
from app.graph.build import build_manus_graph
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
    """清取消表与 task store。"""
    reg.reset_cancel_registry_for_tests()
    reset_task_store_singleton_for_tests()


def test_success_promote_then_resume_projection(tmp_path: Path):
    """成功收尾晋升后，续聊近窗仍可见已提交轮，并可带本轮短期。"""
    rid_ok = "run-m4-ok"
    rid_next = "run-m4-next"
    out = persist_run_artifacts(
        thread_id="tid-m4-ok",
        user_prompt="finish please",
        result={
            "status": "completed",
            "end_reason": "ok",
            "step": 1,
            "step_logs": ["done"],
            "final_answer": "all good",
        },
        task_store=_FakeTaskStore(),
        run_id=rid_ok,
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
        existing_committed_run_ids=[],
        existing_suppressed_run_ids=[],
    )
    assert rid_ok in out["committed_run_ids"]
    assert rid_ok not in out["suppressed_run_ids"]
    assert "run_end" in Path(out["event_log_path"]).read_text(encoding="utf-8")

    msgs = [
        HumanMessage(
            content="finish please",
            additional_kwargs={"run_id": rid_ok},
        ),
        AIMessage(content="all good"),
        HumanMessage(
            content="follow up",
            additional_kwargs={"run_id": rid_next},
        ),
    ]
    built = build_model_context(
        msgs,
        max_turns=8,
        summary_enabled=False,
        suppressed_run_ids=[],
        committed_run_ids=list(out["committed_run_ids"]),
        current_run_id=rid_next,
    )
    blob = " | ".join(str(m.content) for m in built.messages)
    assert "finish please" in blob
    assert "follow up" in blob


def test_cancel_no_promote_surface_hidden(tmp_path: Path):
    """取消收尾不晋升；续聊投影不含取消轮；日志仍有。"""
    rid_bad = "run-m4-bad"
    rid_good = "run-m4-good"
    last: dict = {
        "messages": [
            HumanMessage(
                content="stop this",
                additional_kwargs={"run_id": rid_bad},
            ),
            AIMessage(content="half"),
        ],
        "step": 1,
        "step_logs": ["mid"],
        "suppressed_run_ids": [],
        "committed_run_ids": [],
        "run_id": rid_bad,
    }
    done = _finish_cancelled_run(
        tid="tid-m4-c",
        last_values=last,
        user_prompt="stop this",
        persist_event_log=False,
        task_store=_FakeTaskStore(),
        run_id=rid_bad,
    )
    assert done["status"] == "cancelled"
    assert rid_bad in last["suppressed_run_ids"]
    assert rid_bad not in (last.get("committed_run_ids") or [])

    log = persist_run_artifacts(
        thread_id="tid-m4-clog",
        user_prompt="stop this",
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
        existing_committed_run_ids=[],
    )
    assert "run_end" in Path(log["event_log_path"]).read_text(encoding="utf-8")

    msgs = list(last["messages"]) + [
        HumanMessage(
            content="restart clean",
            additional_kwargs={"run_id": rid_good},
        ),
        AIMessage(content="fresh"),
    ]
    built = build_model_context(
        msgs,
        max_turns=8,
        summary_enabled=False,
        suppressed_run_ids=list(last["suppressed_run_ids"]),
        committed_run_ids=list(last.get("committed_run_ids") or []),
        current_run_id=rid_good,
    )
    blob = " | ".join(str(m.content) for m in built.messages)
    assert "stop this" not in blob
    assert "half" not in blob
    assert "restart clean" in blob
    assert "fresh" in blob


def test_graph_still_has_persist_run():
    """收口后图仍含 persist_run 结束节点。"""
    model = ScriptedChatModel(responses=[AIMessage(content="x")])
    graph = build_manus_graph(model, tools=get_phase1_tools())
    assert "persist_run" in set(graph.get_graph().nodes)
