"""MEM-LAYERS M1：短期字段名单 + 开跑/续聊重置。"""

from __future__ import annotations

from app.context.memory_layers import SHORT_TERM_KEYS, short_term_reset_values
from app.runtime.ingress import build_fresh_invoke_input, build_resume_invoke_input


def test_short_term_keys_cover_core_fields():
    """短期名单含 step_logs / plan / run_id，不含会话 suppress。"""
    assert "step_logs" in SHORT_TERM_KEYS
    assert "plan" in SHORT_TERM_KEYS
    assert "run_id" in SHORT_TERM_KEYS
    assert "suppressed_run_ids" not in SHORT_TERM_KEYS
    assert "messages" not in SHORT_TERM_KEYS
    assert "rolling_summary" not in SHORT_TERM_KEYS


def test_fresh_short_term_initial_empty_logs():
    """新会话：短期初值，step_logs 空，run_id 已设。"""
    data = build_fresh_invoke_input("hello", 5, run_id="run-fresh")
    assert data["run_id"] == "run-fresh"
    assert data["step_logs"] == []
    assert data["step"] == 0
    assert data["status"] == "running"
    assert data["plan"] == []
    assert data["suppressed_run_ids"] == []


def test_resume_resets_short_term_keeps_session_keys_absent():
    """
    续聊：写入新 run 的短期初值；不带 suppressed_run_ids / rolling_summary 键。
    """
    data = build_resume_invoke_input("next", run_id="run-next")
    assert data["run_id"] == "run-next"
    assert data["step_logs"] == []
    assert data["step"] == 0
    assert data["plan"] == []
    assert data["persist_run_done"] is False
    assert "suppressed_run_ids" not in data
    assert "rolling_summary" not in data


def test_resume_isolates_run_id_from_previous_short_term():
    """换 run_id 后短期与上轮身份隔离（字段级）。"""
    prev = short_term_reset_values(run_id="old")
    prev["step_logs"] = ["old-log"]
    prev["step"] = 3
    nxt = build_resume_invoke_input("again", run_id="new")
    assert nxt["run_id"] == "new"
    assert nxt["step_logs"] == []
    assert nxt["step"] == 0
    assert nxt["run_id"] != prev["run_id"]


def test_short_term_reset_values_keys_subset():
    """reset 字典的键都在 SHORT_TERM_KEYS 内。"""
    vals = short_term_reset_values(run_id="r")
    assert set(vals.keys()) <= SHORT_TERM_KEYS
