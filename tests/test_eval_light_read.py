"""V7：纯读轻验 / 写改重规则。"""

from __future__ import annotations

from pathlib import Path

from app.evaluation import (
    acceptance_for_step,
    evaluate_tool_result,
    is_light_read_tool,
    update_plan_after_tools_with_eval,
)
from app.plan import Plan


def test_light_read_tools_set():
    """读类在白名单内。"""
    assert is_light_read_tool("read_file")
    assert is_light_read_tool("grep")
    assert not is_light_read_tool("write_file")
    assert not is_light_read_tool("run_shell")


def test_read_forces_tool_ok_even_if_step_wants_file_contains():
    """门控开：纯读忽略步上 file_contains，只留 tool_ok。"""
    plan = Plan.from_steps(["读配置"])
    acc = acceptance_for_step(
        plan,
        tool_name="read_file",
        plan_acceptance=[{"type": "file_contains", "path": "a.txt", "text": "x"}],
        light_read_gate=True,
    )
    assert acc == {"type": "tool_ok"}

    raw = acceptance_for_step(
        plan,
        tool_name="read_file",
        plan_acceptance=[{"type": "file_contains", "path": "a.txt", "text": "x"}],
        light_read_gate=False,
    )
    assert raw["type"] == "file_contains"


def test_write_keeps_heavy_rule(tmp_path: Path):
    """写类仍可走 file_exists。"""
    f = tmp_path / "a.txt"
    f.write_text("hi", encoding="utf-8")
    er = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_exists", "path": "a.txt"},
        workspace_root=tmp_path,
    )
    assert er.passed and er.rule == "file_exists"


def test_read_ok_content_advances_without_file_check():
    """纯读：内容非 error 即通过并推进（即使 acceptance 曾挂文件规则）。"""
    plan = Plan.from_steps(["读一下", "下一步"])
    state = {
        **plan.to_state_updates(),
        "plan_acceptance": [
            {"type": "file_contains", "path": "missing.txt", "text": "nope"},
            {"type": "tool_ok"},
        ],
        "step_retry_count": 0,
    }
    patch = update_plan_after_tools_with_eval(
        state,
        [("read_file", "file body without checking disk")],
        light_read_gate=True,
    )
    assert patch["plan_step_index"] == 1
    assert patch["last_eval"]["rule"] == "tool_ok"
    assert patch["last_eval"]["passed"] is True
