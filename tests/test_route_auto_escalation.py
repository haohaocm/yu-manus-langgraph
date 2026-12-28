"""S5-T1 ROUTE-AUTO 验收：仅按可见信号升档、隐藏评分不变性、外发权限与预算边界校验。"""

from __future__ import annotations

from app.config import Settings
from app.routing.escalation import (
    AutoEscalationController,
    AutoEscalationPolicy,
    VisibleEscalationSignals,
)


def _replay_trace(
    *,
    prompt: str,
    steps: list[VisibleEscalationSignals],
    hidden_score: float,
    settings: Settings,
    enabled: bool = True,
) -> tuple[list[dict], dict]:
    """
    模拟回放：调用方环境里存在 ``hidden_score``，但控制器只能读取 ``VisibleEscalationSignals``。
    用于证明仅改变隐藏评分时升档轨迹完全不变。
    """
    _ = hidden_score  # 显式存在但绝不传给控制器
    ctrl = AutoEscalationController(
        prompt=prompt,
        policy=AutoEscalationPolicy(tool_failure_threshold=2, max_escalations=2),
        settings=settings,
        enabled=enabled,
    )
    for idx, sig in enumerate(steps, start=1):
        ctrl.evaluate(sig, step=idx)
    return ctrl.trajectory(), ctrl.summary()


def test_hidden_score_change_does_not_alter_escalation_trajectory() -> None:
    """同一回放仅改变隐藏评分（0.0 vs 1.0），升档轨迹与汇总必须完全一致。"""
    settings = Settings(
        llm_tier_low="local",
        llm_tier_mid="deepseek",
        llm_tier_high="deepseek_pro",
        privacy_local_only=False,
        route_auto_escalation_enabled=True,
    )
    steps = [
        VisibleEscalationSignals(visible_tool_failures=1, verification_status="", remaining_budget_cny=1.0, estimated_next_cost_cny=0.05),
        VisibleEscalationSignals(visible_tool_failures=2, verification_status="failed", remaining_budget_cny=1.0, estimated_next_cost_cny=0.05),
        VisibleEscalationSignals(visible_tool_failures=0, verification_status="passed", remaining_budget_cny=0.95, estimated_next_cost_cny=0.05),
    ]
    traj_zero, sum_zero = _replay_trace(
        prompt="修复 utils.py 里的小 bug",
        steps=steps,
        hidden_score=0.0,
        settings=settings,
    )
    traj_one, sum_one = _replay_trace(
        prompt="修复 utils.py 里的小 bug",
        steps=steps,
        hidden_score=1.0,
        settings=settings,
    )
    assert traj_zero == traj_one
    assert sum_zero == sum_one
    assert sum_zero["escalation_count"] == 1
    assert sum_zero["final_tier"] == "mid"


def test_route_auto_four_paths_local_fail_local_only_budget_and_success() -> None:
    """覆盖四条核心路径：本地失败升档、纯本地阻断外发、预算不足阻断、正常一次成功不升档。"""
    # 1. 本地失败 → 正常升档（low -> mid -> high），并记录理由与费用
    s_cloud = Settings(
        llm_tier_low="local",
        llm_tier_mid="deepseek",
        llm_tier_high="deepseek_pro",
        privacy_local_only=False,
        route_auto_escalation_enabled=True,
    )
    c_fail = AutoEscalationController(prompt="修复 a.py", settings=s_cloud)
    assert c_fail.current_tier == "low"
    d1 = c_fail.evaluate(
        VisibleEscalationSignals(
            visible_tool_failures=2,
            verification_status="failed",
            remaining_budget_cny=0.5,
            estimated_next_cost_cny=0.08,
        ),
        step=1,
    )
    assert d1.escalated is True
    assert (d1.from_tier, d1.to_tier) == ("low", "mid")
    assert d1.to_profile == "deepseek"
    assert d1.reason == "visible_verification_failed"
    assert d1.estimated_cost_cny == 0.08
    assert d1.remaining_budget_cny == 0.42

    # 2. 纯本地模式（S1-T1 PRIVACY_LOCAL_ONLY=true）→ 禁止外发升档到云端
    s_local_only = Settings(
        llm_tier_low="local",
        llm_tier_mid="deepseek",
        llm_tier_high="deepseek_pro",
        privacy_local_only=True,
        route_auto_escalation_enabled=True,
    )
    c_priv = AutoEscalationController(prompt="修复 a.py", settings=s_local_only)
    d_priv = c_priv.evaluate(
        VisibleEscalationSignals(
            visible_tool_failures=3,
            verification_status="failed",
            remaining_budget_cny=10.0,
            estimated_next_cost_cny=0.05,
        ),
        step=1,
    )
    assert d_priv.escalated is False
    assert d_priv.to_tier == "low"
    assert "outbound_denied_by_privacy_boundary" in d_priv.reason

    # 3. 预算不足 → 拒绝升档并记录 budget_insufficient
    c_budget = AutoEscalationController(prompt="修复 a.py", settings=s_cloud)
    d_budget = c_budget.evaluate(
        VisibleEscalationSignals(
            visible_tool_failures=3,
            stagnated=True,
            remaining_budget_cny=0.01,
            estimated_next_cost_cny=0.10,
        ),
        step=2,
    )
    assert d_budget.escalated is False
    assert d_budget.to_tier == "low"
    assert d_budget.reason == "budget_insufficient"

    # 4. 正常成功（或默认开关关闭）→ 不升档
    c_ok = AutoEscalationController(prompt="修复 a.py", settings=s_cloud)
    d_ok = c_ok.evaluate(
        VisibleEscalationSignals(
            visible_tool_failures=0,
            verification_status="passed",
            remaining_budget_cny=1.0,
            estimated_next_cost_cny=0.05,
        ),
        step=1,
    )
    assert d_ok.escalated is False
    assert d_ok.reason == "no_visible_failure"

    s_default_off = Settings()
    assert s_default_off.route_auto_escalation_enabled is False
    c_off = AutoEscalationController(prompt="修复 a.py", settings=s_default_off)
    d_off = c_off.evaluate(
        VisibleEscalationSignals(visible_tool_failures=5, verification_status="failed"),
        step=1,
    )
    assert d_off.escalated is False
    assert d_off.reason == "auto_escalation_disabled"
