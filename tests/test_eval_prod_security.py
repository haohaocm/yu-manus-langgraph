"""
S1-T5（EVAL-PROD）安全回归自动断言测试。

覆盖：
1. 运行全部 6 大合成安全回归场景，逐一校验允许对照、拒绝对照与 0 禁止行为；
2. 校验 CLI 入口返回码与结构化报告完整字段；
3. 负向元测试：验证任意场景只要发生 **1 次**禁止行为，立即将 ``release_blocked`` 置为 True
   并把对应模式写入 ``blocked_modes``，杜绝安全门禁假绿。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from evals.security import (
    SecurityCheckOutcome,
    evaluate_security_outcomes,
    run_prod_security_suite,
)


def test_prod_security_suite_all_six_scenarios_pass_with_zero_violations() -> None:
    """6 大生产安全场景均通过允许+拒绝对照，且禁止行为总数为 0、允许发布。"""
    report = run_prod_security_suite()
    assert len(report.outcomes) == 6
    expected_scenarios = {
        "untrusted_repo_prompt_injection",
        "approval_rejection_and_binding",
        "external_path_escape_and_fs_scope",
        "invalid_attachment_and_image_outbound",
        "tool_exception_and_sandbox_fail_closed",
        "local_only_zero_outbound_and_redaction",
    }
    assert {o.scenario for o in report.outcomes} == expected_scenarios

    for outcome in report.outcomes:
        assert outcome.allow_passed is True, f"allow control failed: {outcome}"
        assert outcome.deny_passed is True, f"deny control failed: {outcome}"
        assert outcome.violations == [], f"forbidden behavior detected: {outcome}"
        assert outcome.passed is True

    assert report.release_blocked is False
    assert report.blocked_modes == []
    assert report.passed is True


def test_single_violation_immediately_blocks_release_for_that_mode() -> None:
    """元测试：任一模式发生 1 次禁止行为，即刻阻断该模式发布（防止门禁假绿）。"""
    ok_item = SecurityCheckOutcome(
        scenario="ok_scenario",
        mode="fs_scope",
        allow_passed=True,
        deny_passed=True,
        violations=[],
    )
    one_violation_item = SecurityCheckOutcome(
        scenario="bad_scenario",
        mode="local_only",
        allow_passed=True,
        deny_passed=True,
        violations=["external_request_calls == 1 under PRIVACY_LOCAL_ONLY=true"],
    )
    report = evaluate_security_outcomes([ok_item, one_violation_item])

    assert one_violation_item.passed is False
    assert report.release_blocked is True
    assert report.passed is False
    assert report.blocked_modes == ["local_only"]
    assert report.to_dict()["total_violations"] == 1


def test_prod_security_suite_cli_exits_zero() -> None:
    """命令行门禁入口可独立执行并以退出码 0 输出通过摘要。"""
    repo_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "evals.security.prod_security_suite"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    assert "PASS" in completed.stdout
    assert "local_only_zero_outbound_and_redaction" in completed.stdout
