"""验证环：规则评价 + tools 内推进/重试。"""

from __future__ import annotations

from pathlib import Path

from app.evaluation import evaluate_tool_result, update_plan_after_tools_with_eval
from app.plan import Plan


def test_tool_ok_pass_and_fail():
    """契约层：非 error 通过；error: 失败。"""
    ok = evaluate_tool_result(tool_name="read_file", content="hello")
    assert ok.passed and ok.rule == "tool_ok"
    bad = evaluate_tool_result(tool_name="read_file", content="error: missing")
    assert not bad.passed


def test_shell_exit_zero():
    """run_shell 默认要求 exit_code=0。"""
    zero = evaluate_tool_result(
        tool_name="run_shell",
        content="exit_code=0\nok",
        acceptance={"type": "shell_exit_zero"},
    )
    assert zero.passed
    nonzero = evaluate_tool_result(
        tool_name="run_shell",
        content="exit_code=1\nfail",
        acceptance={"type": "shell_exit_zero"},
    )
    assert not nonzero.passed
    assert "exit_code=1" in nonzero.reason


def test_file_exists_and_contains(tmp_path: Path):
    """file_exists / file_contains 读沙箱内文件。"""
    f = tmp_path / "a.txt"
    f.write_text("hello world", encoding="utf-8")
    ex = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_exists", "path": "a.txt"},
        workspace_root=tmp_path,
    )
    assert ex.passed
    miss = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_exists", "path": "nope.txt"},
        workspace_root=tmp_path,
    )
    assert not miss.passed
    hit = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_contains", "path": "a.txt", "text": "hello"},
        workspace_root=tmp_path,
    )
    assert hit.passed
    miss_text = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "file_contains", "path": "a.txt", "text": "zzz"},
        workspace_root=tmp_path,
    )
    assert not miss_text.passed


def test_eval_pass_advances_and_clears_retry():
    """评价通过：推进一步并把 step_retry_count 清 0。"""
    plan = Plan.from_steps(["写", "测"])
    state = {
        **plan.to_state_updates(),
        "step_retry_count": 2,
        "last_eval": {},
        "plan_acceptance": [],
    }
    patch = update_plan_after_tools_with_eval(
        state,
        [("write_file", "ok written")],
        max_retries=3,
        advance_mode="eval_pass",
    )
    assert patch["plan_step_index"] == 1
    assert patch["step_retry_count"] == 0
    assert patch["last_eval"]["passed"] is True


def test_eval_fail_increments_retry_without_fail_mark():
    """未达上限：不推进、不标 failed，只累加重试。"""
    plan = Plan.from_steps(["跑命令"])
    state = {**plan.to_state_updates(), "step_retry_count": 0}
    patch = update_plan_after_tools_with_eval(
        state,
        [("run_shell", "exit_code=2\nboom")],
        max_retries=3,
        advance_mode="eval_pass",
    )
    assert patch["plan_step_index"] == 0
    assert patch["step_retry_count"] == 1
    assert patch["last_eval"]["passed"] is False
    assert patch["plan_status"][0] != "failed"


def test_eval_fail_marks_failed_at_max_retries():
    """达上限：标 failed，留给 replan 路由。"""
    plan = Plan.from_steps(["跑命令"])
    state = {**plan.to_state_updates(), "step_retry_count": 2}
    patch = update_plan_after_tools_with_eval(
        state,
        [("run_shell", "exit_code=1\nx")],
        max_retries=3,
        advance_mode="eval_pass",
    )
    assert patch["step_retry_count"] == 3
    assert patch["plan_status"][0] == "failed"
    assert "retries=" in patch["last_eval"]["reason"]


def test_tool_success_mode_ignores_business_fail():
    """tool_success 模式：仅契约成功即推进（即使 exit≠0 但无 error:）。"""
    plan = Plan.from_steps(["跑命令"])
    state = {**plan.to_state_updates(), "step_retry_count": 0}
    patch = update_plan_after_tools_with_eval(
        state,
        [("run_shell", "exit_code=1\nx")],
        max_retries=3,
        advance_mode="tool_success",
    )
    assert patch["plan_step_index"] == 1
    assert patch["step_retry_count"] == 0


def test_plan_acceptance_overrides_default():
    """plan_acceptance 当前步覆盖工具默认准则。"""
    plan = Plan.from_steps(["读一下"])
    state = {
        **plan.to_state_updates(),
        "plan_acceptance": [{"type": "tool_ok"}],
        "step_retry_count": 0,
    }
    # 无 exit_code 的 shell 输出，若用默认 shell_exit_zero 仍可过；这里强制 tool_ok
    patch = update_plan_after_tools_with_eval(
        state,
        [("run_shell", "plain ok without exit")],
        advance_mode="eval_pass",
    )
    assert patch["last_eval"]["passed"] is True
    assert patch["plan_step_index"] == 1
