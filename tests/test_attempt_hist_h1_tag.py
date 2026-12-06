"""ATTEMPT-HIST H1：用户消息打 run_id；suppressed_run_ids 字段。"""

from __future__ import annotations

from app.graph.state import ManusState
from app.runtime import cancel_registry as reg
from app.runtime.ingress import (
    build_fresh_invoke_input,
    build_resume_invoke_input,
    prepare_ingress,
)
from app.context.events import reset_run_event_buffers_for_tests


def setup_function() -> None:
    """用例前清空取消表与 EventLog 缓冲。"""
    reg.reset_cancel_registry_for_tests()
    reset_run_event_buffers_for_tests()


def test_fresh_tags_run_id_and_empty_suppressed():
    """新会话：用户消息带 run_id，suppressed_run_ids=[]。"""
    rid = "run-h1-a"
    data = build_fresh_invoke_input("hello", 5, run_id=rid)
    assert data["suppressed_run_ids"] == []
    assert data["run_id"] == rid
    msg = data["messages"][0]
    assert msg.additional_kwargs.get("run_id") == rid


def test_resume_tags_run_id_without_touching_suppressed_key():
    """续聊：打标 run_id，且不带 suppressed_run_ids 键。"""
    rid = "run-h1-b"
    data = build_resume_invoke_input("again", run_id=rid)
    assert "suppressed_run_ids" not in data
    assert data["messages"][0].additional_kwargs.get("run_id") == rid


def test_prepare_ingress_wires_kwargs_run_id():
    """prepare_ingress 的 run_id 与用户消息 additional_kwargs 一致。"""
    ctx = prepare_ingress("tagged", thread_id=None, max_steps=3, resume=False)
    msg = ctx.invoke_input["messages"][0]
    assert msg.additional_kwargs.get("run_id") == ctx.run_id
    assert ctx.invoke_input["suppressed_run_ids"] == []


def test_manus_state_has_suppressed_run_ids():
    """ManusState 声明 suppressed_run_ids。"""
    assert "suppressed_run_ids" in getattr(ManusState, "__annotations__", {})
