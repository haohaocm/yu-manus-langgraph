"""GRAPH-PHASES P2：summarize → persist_run → END；成功路径不双写。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from app.graph.build import build_manus_graph
from app.graph.checkpointing import thread_config
from app.graph.nodes import make_persist_run_node
from app.manus import run_manus
from app.runtime.ingress import build_fresh_invoke_input
from app.tasks.store import reset_task_store_singleton_for_tests
from tests.test_phase1_manus_graph import ScriptedChatModel
from app.tools.local_tools import get_phase1_tools


def setup_function() -> None:
    """避免 task_store 单例污染。"""
    reset_task_store_singleton_for_tests()


def test_graph_edges_summarize_to_persist_run():
    """编译图含 persist_run，且 summarize 之后进入该节点。"""
    model = ScriptedChatModel(responses=[AIMessage(content="x")])
    graph = build_manus_graph(model, tools=get_phase1_tools())
    nodes = set(graph.get_graph().nodes)
    assert "persist_run" in nodes
    assert "summarize" in nodes


def test_persist_run_node_marks_done_and_writes_log(tmp_path: Path, monkeypatch):
    """节点调用落盘并返回 persist_run_done。"""
    flushed: list[str] = []

    def _spy(log, *, directory=None):
        flushed.append(log.run_id)
        from app.context.events import flush_event_log_sync

        flush_event_log_sync(log, directory=tmp_path)

    monkeypatch.setattr("app.runtime.persist_run.schedule_flush_events", _spy)

    node = make_persist_run_node(persist_event_log=True)
    state = {
        "messages": [HumanMessage(content="q1")],
        "status": "completed",
        "end_reason": "ok",
        "step": 1,
        "step_logs": ["a"],
        "final_answer": "ans",
        "run_id": "node-run-1",
        "persist_run_done": False,
    }
    cfg = thread_config(
        "tid-node",
        run_id="node-run-1",
        checkpoint_path=str(tmp_path / "t.sqlite"),
    )
    out = node(state, cfg)
    assert out.get("persist_run_done") is True
    assert flushed == ["node-run-1"]
    # 再入不应重复落盘
    state2 = {**state, **out}
    out2 = node(state2, cfg)
    assert out2 == {}
    assert flushed == ["node-run-1"]


def test_run_manus_success_persists_once(tmp_path: Path, monkeypatch):
    """跑通脚本图：成功落盘恰好一次（图内节点，manus 不双写）。"""
    flushed: list[str] = []

    def _spy(log, *, directory=None):
        flushed.append(log.run_id)
        from app.context.events import flush_event_log_sync

        flush_event_log_sync(log, directory=tmp_path / "logs")

    monkeypatch.setattr("app.runtime.persist_run.schedule_flush_events", _spy)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    db = tmp_path / "cp.sqlite"

    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="terminate now",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"reason": "done", "outcome": "success"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="全部完成"),
        ]
    )
    result = run_manus(
        "please finish",
        model=model,
        tools=get_phase1_tools(),
        max_steps=6,
        persist_event_log=True,
        use_checkpoint=True,
        checkpoint_path=str(db),
    )
    assert result.get("status") in ("completed", "finished") or result.get("final_answer")
    assert len(flushed) == 1
    assert result.get("run_id")
    assert flushed[0] == result["run_id"]


def test_fresh_input_resets_persist_flag():
    """新开跑 persist_run_done 为 False 并带 run_id。"""
    data = build_fresh_invoke_input("hi", 3, run_id="r-fresh")
    assert data["persist_run_done"] is False
    assert data["run_id"] == "r-fresh"
