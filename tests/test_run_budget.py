"""S4-T3（RUN-BUDGET）单测：停滞阶梯响应并存补丁、改码后同命令可重试、预算耗尽零付费调用。"""

from __future__ import annotations

import json
from pathlib import Path

from app.runtime.run_budget import (
    RunBudgetGuard,
    RunBudgetPolicy,
    StagnationAction,
)


def test_stagnation_escalation_stops_and_saves_patch_while_code_change_allows_retry(
    tmp_path: Path,
) -> None:
    """
    1. 相同命令但代码补丁摘要变化 → 清零停滞，允许重试；
    2. 相同错误、无新证据且补丁不变 → 依次 switch_strategy → replan → ask_help → stop_and_save_patch。
    """
    guard = RunBudgetGuard(
        "run_stag_1",
        policy=RunBudgetPolicy(max_stagnant_steps=4, max_repeat_ops=5),
        patch_save_dir=tmp_path / "patches",
    )

    # 第 1 步跑 pytest 失败（基线补丁 p0）
    d0 = guard.record_step(
        "s0", op_sig="pytest -q", error_sig="AssertionError: 1!=2", patch_digest="p0"
    )
    assert d0.action == StagnationAction.CONTINUE

    # 改了代码（patch_digest 变为 p1）后再跑完全相同的 pytest -q → 允许重试，停滞归零
    d_retry = guard.record_step(
        "s1", op_sig="pytest -q", error_sig="AssertionError: 1!=2", patch_digest="p1"
    )
    assert d_retry.action == StagnationAction.CONTINUE
    assert d_retry.stagnant_streak == 0

    # 接下来代码不变（p1）、错误相同、无新证据连续空转 → 严格按阶梯升级直到终止并落盘补丁
    d1 = guard.record_step(
        "s2", op_sig="pytest -q", error_sig="AssertionError: 1!=2", patch_digest="p1"
    )
    assert d1.action == StagnationAction.SWITCH_STRATEGY and not d1.should_stop

    d2 = guard.record_step(
        "s3", op_sig="pytest -q", error_sig="AssertionError: 1!=2", patch_digest="p1"
    )
    assert d2.action == StagnationAction.REPLAN and not d2.should_stop

    d3 = guard.record_step(
        "s4", op_sig="pytest -q", error_sig="AssertionError: 1!=2", patch_digest="p1"
    )
    assert d3.action == StagnationAction.ASK_HELP and not d3.should_stop

    d4 = guard.record_step(
        "s5",
        op_sig="pytest -q",
        error_sig="AssertionError: 1!=2",
        patch_digest="p1",
        patch_text="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x=1\n+x=2\n",
    )
    assert d4.action == StagnationAction.STOP_AND_SAVE_PATCH
    assert d4.should_stop is True
    assert d4.saved_patch_path is not None
    saved = json.loads(Path(d4.saved_patch_path).read_text(encoding="utf-8"))
    assert saved["patch_digest"] == "p1"
    assert "+x=2" in saved["patch_text"]


def test_budget_exhausted_blocks_any_new_paid_calls(tmp_path: Path) -> None:
    """费用/Token 预算耗尽后，can_start_paid_call 返回 False，模拟付费调用计数不再增长。"""
    now = {"t": 0.0}
    guard = RunBudgetGuard(
        "run_budget_cap",
        policy=RunBudgetPolicy(max_cost_cny=0.10, max_tokens=2000, max_duration_sec=60.0),
        clock=lambda: now["t"],
        patch_save_dir=tmp_path / "patches2",
    )

    paid_calls = 0
    for i in range(5):
        if not guard.can_start_paid_call(estimated_cost_cny=0.04, estimated_tokens=500):
            break
        paid_calls += 1
        guard.record_step(
            f"s{i}",
            patch_digest=f"p{i}",
            cost_delta_cny=0.04,
            tokens_delta=500,
        )

    # 预算 0.10，每次 0.04：第 1 次 0.04，第 2 次 0.08，第 3 次预估 0.12 >= 0.10 被阻断
    assert paid_calls == 2
    assert guard.budget_exhausted is True
    assert guard.can_start_paid_call(estimated_cost_cny=0.001) is False
