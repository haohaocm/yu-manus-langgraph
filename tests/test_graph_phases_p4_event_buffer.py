"""GRAPH-PHASES P4：过程 EventLog 缓冲，结束再 flush。"""

from __future__ import annotations

from pathlib import Path

from app.context import events as ev
from app.runtime.ingress import prepare_ingress
from app.runtime.persist_run import persist_run_artifacts
from app.runtime import cancel_registry as reg


def setup_function() -> None:
    """清空取消表与 EventLog 缓冲。"""
    reg.reset_cancel_registry_for_tests()
    ev.reset_run_event_buffers_for_tests()


def test_mirror_step_logs_appends_progressively():
    """step_logs 分两次镜像，事件按序增加且不重复。"""
    log = ev.begin_run_event_log("rid-p4", "hello")
    ev.mirror_step_logs("rid-p4", ["a"])
    ev.mirror_step_logs("rid-p4", ["a", "b"])
    ev.mirror_step_logs("rid-p4", ["a", "b"])  # 无新行
    types = [e["type"] for e in log.snapshot()]
    assert types == ["run_start", "step_log", "step_log"]
    assert [e.get("text") for e in log.snapshot() if e["type"] == "step_log"] == ["a", "b"]


def test_finalize_uses_buffer_then_clears():
    """take_and_finalize 补 run_end 并移除缓冲。"""
    ev.begin_run_event_log("rid-fin", "q")
    ev.mirror_step_logs("rid-fin", ["s1"])
    ev.append_run_event("rid-fin", "node", node="reason")
    final = ev.take_and_finalize_run_event_log(
        "rid-fin",
        user_prompt="q",
        result={
            "status": "completed",
            "end_reason": "ok",
            "step": 1,
            "step_logs": ["s1", "s2"],
            "final_answer": "ans",
        },
    )
    types = [e["type"] for e in final.snapshot()]
    assert types[0] == "run_start"
    assert "node" in types
    assert types.count("step_log") == 2
    assert types[-1] == "run_end"
    assert ev.get_run_event_log("rid-fin") is None


def test_persist_prefers_process_buffer(tmp_path: Path):
    """persist_run_artifacts 落盘内容来自过程缓冲（含 node 事件）。"""
    ev.begin_run_event_log("rid-pers", "prompt")
    ev.append_run_event("rid-pers", "node", node="plan_clf")
    out = persist_run_artifacts(
        thread_id="t1",
        user_prompt="prompt",
        result={
            "status": "completed",
            "end_reason": "",
            "step": 0,
            "step_logs": ["only-at-end"],
            "final_answer": "x",
        },
        task_store=None,
        run_id="rid-pers",
        persist_event_log=True,
        event_log_directory=tmp_path,
        flush_sync=True,
    )
    snap = out["event_snapshot"]
    assert any(e.get("type") == "node" and e.get("node") == "plan_clf" for e in snap)
    assert any(e.get("type") == "step_log" and e.get("text") == "only-at-end" for e in snap)
    text = Path(out["event_log_path"]).read_text(encoding="utf-8")
    assert "plan_clf" in text


def test_prepare_ingress_begins_event_buffer():
    """开跑即有过程缓冲。"""
    ctx = prepare_ingress("hi buffer", thread_id=None, max_steps=2, resume=False)
    buf = ev.get_run_event_log(ctx.run_id)
    assert buf is not None
    assert buf.snapshot()[0]["type"] == "run_start"
