"""MEM-FACADES F1：ShortTermMemory 与 ingress 开跑重置。"""

from __future__ import annotations

from app.context.memories import ShortTermMemory
from app.context.memory_layers import SHORT_TERM_KEYS, short_term_reset_values
from app.runtime.ingress import build_fresh_invoke_input, build_resume_invoke_input


def test_for_new_run_matches_short_term_reset():
    """门面 for_new_run 与 memory_layers 重置字典一致。"""
    via_facade = ShortTermMemory.for_new_run("r-f1")
    via_legacy = short_term_reset_values(run_id="r-f1")
    assert via_facade == via_legacy
    assert set(via_facade.keys()) <= SHORT_TERM_KEYS


def test_from_state_and_close():
    """from_state 抽短期字段；close 只改语义标记。"""
    state = {
        "run_id": "r1",
        "step_logs": ["a"],
        "plan": [],
        "messages": ["ignore"],
        "suppressed_run_ids": ["x"],
    }
    stm = ShortTermMemory.from_state(state)
    assert stm.run_id == "r1"
    assert stm.step_logs == ["a"]
    assert "messages" not in stm.as_state_patch()
    assert stm.closed is False
    stm.close()
    assert stm.closed is True


def test_ingress_fresh_uses_short_term_facade():
    """开跑 invoke_input 含短期初值（经 ShortTermMemory）。"""
    data = build_fresh_invoke_input("hi", 3, run_id="fresh-f1")
    assert data["run_id"] == "fresh-f1"
    assert data["step_logs"] == []
    assert data["step"] == 0


def test_ingress_resume_uses_short_term_facade():
    """续聊只重置短期，不带会话 suppress 键。"""
    data = build_resume_invoke_input("next", run_id="resume-f1")
    assert data["run_id"] == "resume-f1"
    assert data["step_logs"] == []
    assert "suppressed_run_ids" not in data
