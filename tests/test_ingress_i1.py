"""INGRESS-PRE I1：prepare_ingress 规范化与清取消旗标。"""

from __future__ import annotations

from app.runtime import cancel_registry as reg
from app.runtime.ingress import (
    normalize_client_thread_id,
    prepare_hitl_resume,
    prepare_ingress,
)


def setup_function() -> None:
    """用例前清空取消表。"""
    reg.reset_cancel_registry_for_tests()


def test_normalize_rejects_pending_placeholder():
    """FE 占位符 (pending) 视为未传 thread_id。"""
    assert normalize_client_thread_id(None) is None
    assert normalize_client_thread_id("") is None
    assert normalize_client_thread_id("(pending)") is None
    assert normalize_client_thread_id("pending") is None
    assert normalize_client_thread_id("  real-tid  ") == "real-tid"


def test_prepare_pending_placeholder_creates_new_thread():
    """传入 (pending) 时按新会话发号，不续聊脏 checkpoint。"""
    ctx = prepare_ingress("hi", thread_id="(pending)", max_steps=3, resume=False)
    assert ctx.thread_is_new is True
    assert ctx.thread_id != "(pending)"


def test_prepare_new_thread_clears_cancel_and_builds_fresh_input():
    """新会话：生成 tid、clear 后未取消、invoke_input 含 max_steps。"""
    reg.request_cancel("will-not-matter")
    ctx = prepare_ingress("  hello world  ", thread_id=None, max_steps=7, resume=False)
    assert ctx.thread_is_new is True
    assert ctx.thread_id
    assert ctx.message == "hello world"
    assert ctx.max_steps == 7
    assert ctx.cancel_cleared is True
    assert reg.is_cancelled(ctx.thread_id) is False
    assert ctx.resume is False
    assert ctx.invoke_input["max_steps"] == 7
    assert ctx.invoke_input["status"] == "running"
    assert ctx.run_id
    msgs = ctx.invoke_input["messages"]
    assert len(msgs) == 1
    assert msgs[0].content == "hello world"


def test_prepare_resume_incremental_input():
    """续聊：增量消息 + 重置本轮短期；不覆盖会话 suppress 键。"""
    ctx = prepare_ingress(
        "follow up",
        thread_id="fixed-tid",
        max_steps=3,
        resume=True,
    )
    assert ctx.thread_id == "fixed-tid"
    assert ctx.thread_is_new is False
    assert ctx.resume is True
    assert ctx.invoke_input["plan"] == []
    assert ctx.invoke_input["step_logs"] == []
    assert "suppressed_run_ids" not in ctx.invoke_input
    assert ctx.invoke_input["messages"][0].content == "follow up"
    assert reg.is_cancelled("fixed-tid") is False


def test_prepare_default_max_steps_from_settings():
    """max_steps=None 时用 settings 默认且 >=1。"""
    ctx = prepare_ingress("x", thread_id="t-default", max_steps=None, resume=False)
    assert ctx.max_steps >= 1
    assert ctx.invoke_input["max_steps"] == ctx.max_steps


def test_prepare_hitl_resume_clears_flag():
    """HITL 恢复路径清旗标。"""
    reg.request_cancel("hitl-t")
    assert reg.is_cancelled("hitl-t") is True
    rid = prepare_hitl_resume("hitl-t")
    assert rid
    assert reg.is_cancelled("hitl-t") is False


def test_prepare_hitl_resume_reuses_run_id():
    """HITL 恢复必须复用传入的本轮 run_id，不新发号。"""
    same = "run-hitl-same"
    rid = prepare_hitl_resume("hitl-reuse", run_id=same)
    assert rid == same
    assert reg.active_run_id("hitl-reuse") == same
