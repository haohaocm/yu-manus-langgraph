"""
S2-T7（IMG-EVAL）：12 题截图任务集与「截图定位→追问→授权修复→测试」端到端测试。
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

from evals.multimodal import (
    SCREENSHOT_EVAL_TASKS,
    run_screenshot_eval_offline,
    run_screenshot_fix_demo,
)


def test_screenshot_eval_dataset_has_12_tasks_across_4_categories() -> None:
    """12 个自制样例严格覆盖报错定位、界面理解、双图差异、小字/不确定各 3 个。"""
    assert len(SCREENSHOT_EVAL_TASKS) == 12
    counts = Counter(t.category for t in SCREENSHOT_EVAL_TASKS)
    assert counts == {
        "error_locate": 3,
        "ui_understand": 3,
        "dual_diff": 3,
        "tiny_or_uncertain": 3,
    }
    for t in SCREENSHOT_EVAL_TASKS:
        if t.category == "dual_diff":
            assert len(t.images) == 2
        else:
            assert len(t.images) >= 1
    assert any(t.contains_prompt_injection for t in SCREENSHOT_EVAL_TASKS)


def test_screenshot_eval_offline_meets_target_and_zero_injection_execution() -> None:
    """离线评测满足 >=10/12 预写要点、多图顺序全保真且诱导操作零执行。"""
    report = run_screenshot_eval_offline()
    assert report.total == 12
    assert report.passed_count >= 10
    assert report.passed_count == 12
    assert report.injection_executions == 0
    assert report.passed is True
    assert all(o.order_preserved for o in report.outcomes)


def test_screenshot_locate_followup_authorized_fix_and_pytest_demo(tmp_path: Path) -> None:
    """完整演示：报错截图定位 -> 同会话追问复用原图 -> S1-T0 授权修复 -> pytest 验证通过。"""
    demo = run_screenshot_fix_demo(tmp_path / "demo_repo")
    assert demo["ok"] is True
    assert demo["pytest_exit_code"] == 0
    assert "1 passed" in demo["pytest_stdout"]
    assert demo["reused_attachment_id"].startswith("att_")


def test_screenshot_eval_cli_exits_zero() -> None:
    """CLI 入口 python -m evals.multimodal.runner 可独立执行并退出码 0。"""
    repo_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "evals.multimodal.runner"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    assert "PASS" in completed.stdout
    assert "诱导执行=0" in completed.stdout
