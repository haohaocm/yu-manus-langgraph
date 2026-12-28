"""S5-T5 DEEPSEEK-PRO 验收：缓存命中/未命中精确复算、未知单价不记免费、仅替换 high 档困难题对照。"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.pricing import (
    ModelPricing,
    bill_usage_cny,
    register_verified_pricing,
)
from evals.eng.deepseek_pro_ab import (
    HardTaskTrial,
    build_high_tier_swap_settings,
    compare_high_tier_trials,
    render_deepseek_pro_markdown,
)


def test_bill_usage_distinguishes_cache_hit_and_miss_accurately() -> None:
    """用已知用量样例精确复算缓存命中、未命中输入与输出账单。"""
    # deepseek-flash 高峰单价：未命中输入 2.0/1M，缓存命中 0.04/1M，输出 8.0/1M
    # 样例：总输入 1,000,000（缓存命中 600,000，未命中 400,000），输出 250,000
    # 期望：未命中 0.80 元 + 缓存命中 0.024 元 + 输出 2.00 元 = 2.824000 元
    bill = bill_usage_cny(
        model="deepseek-flash",
        input_tokens=1_000_000,
        cached_input_tokens=600_000,
        output_tokens=250_000,
        llm_profile="deepseek",
    )
    assert bill["billing_status"] == "billed"
    assert bill["effective_date"] == "2026-12"
    assert bill["usage"]["uncached_input_tokens"] == 400_000
    assert bill["usage"]["cached_input_tokens"] == 600_000
    assert bill["usage"]["cache_hit_rate"] == 0.6
    assert bill["breakdown"]["uncached_input_cny"] == pytest.approx(0.8, abs=1e-6)
    assert bill["breakdown"]["cached_input_cny"] == pytest.approx(0.024, abs=1e-6)
    assert bill["breakdown"]["output_cny"] == pytest.approx(2.0, abs=1e-6)
    assert bill["total_cny"] == pytest.approx(2.824, abs=1e-6)


def test_unknown_cloud_pricing_never_treated_as_free_and_marks_pending() -> None:
    """未知/未核验云端单价（如尚未录入价格的 deepseek-v4-pro）绝不记成 0 元免费。"""
    bill = bill_usage_cny(
        model="deepseek-v4-pro",
        input_tokens=500_000,
        cached_input_tokens=100_000,
        output_tokens=50_000,
        reasoning_tokens=10_000,
        llm_profile="deepseek_pro",
    )
    assert bill["billing_status"] == "pricing_pending"
    assert bill["total_cny"] is None
    assert "待补单价" in bill["cost_display"]
    assert bill["usage"]["input_tokens"] == 500_000
    assert bill["usage"]["cached_input_tokens"] == 100_000
    assert bill["usage"]["uncached_input_tokens"] == 400_000
    assert bill["usage"]["output_tokens"] == 50_000
    assert bill["usage"]["reasoning_tokens"] == 10_000

    # 登记带日期可核验单价后可精确结算；无日期则直接拒收
    with pytest.raises(ValueError):
        register_verified_pricing(
            "deepseek-v4-pro",
            ModelPricing(input_per_1m=4.0, cached_input_per_1m=0.4, output_per_1m=16.0, effective_date=""),
        )
    table = register_verified_pricing(
        "deepseek-v4-pro",
        ModelPricing(
            input_per_1m=4.0,
            cached_input_per_1m=0.4,
            output_per_1m=16.0,
            effective_date="2026-12-27",
            source_note="官方价目表",
        ),
    )
    billed = bill_usage_cny(
        model="deepseek-v4-pro",
        input_tokens=500_000,
        cached_input_tokens=100_000,
        output_tokens=50_000,
        llm_profile="deepseek_pro",
        pricing_table=table,
    )
    # 未命中 400k*4/1M=1.6 + 命中 100k*0.4/1M=0.04 + 输出 50k*16/1M=0.8 = 2.44 元
    assert billed["billing_status"] == "billed"
    assert billed["effective_date"] == "2026-12-27"
    assert billed["total_cny"] == pytest.approx(2.44, abs=1e-6)


def test_only_high_tier_swapped_and_hard_task_table_handles_pending_and_billed() -> None:
    """仅替换 high 档（low/mid 不变），困难题对照表同时覆盖待补单价与已核验单价两种情形。"""
    base = Settings(llm_tier_low="local", llm_tier_mid="deepseek", llm_tier_high="deepseek")
    swapped = build_high_tier_swap_settings(base, high_profile="deepseek_pro")
    assert swapped.llm_tier_low == "local"
    assert swapped.llm_tier_mid == "deepseek"
    assert swapped.llm_tier_high == "deepseek_pro"

    baseline_trials = [
        HardTaskTrial("kv_tx_rollback", "deepseek-flash", False, 14.0, 200_000, 100_000, 10_000, llm_profile="deepseek"),
        HardTaskTrial("dag_cancel_summary", "deepseek-flash", True, 11.0, 150_000, 50_000, 8_000, llm_profile="deepseek"),
    ]
    candidate_trials = [
        HardTaskTrial("kv_tx_rollback", "deepseek-v4-pro", True, 19.5, 220_000, 120_000, 12_000, llm_profile="deepseek_pro"),
        HardTaskTrial("dag_cancel_summary", "deepseek-v4-pro", True, 15.0, 160_000, 80_000, 9_000, llm_profile="deepseek_pro"),
    ]

    # 情形 1：单价缺失 → 候选总成本为 None 且标记待补，仅输出用量
    rep_pending = compare_high_tier_trials(baseline_trials, candidate_trials)
    assert rep_pending["pass_rate_delta"] == 0.5
    assert rep_pending["candidate_summary"]["total_cost_cny"] is None
    assert rep_pending["cost_delta_cny"] is None
    assert rep_pending["candidate_summary"]["pricing_pending_tasks"] == ["dag_cancel_summary", "kv_tx_rollback"]
    md = render_deepseek_pro_markdown(rep_pending)
    assert "待补单价" in md

    # 情形 2：注入带日期核验单价 → 精确给出候选总成本与差额
    table = register_verified_pricing(
        "deepseek-v4-pro",
        ModelPricing(input_per_1m=4.0, cached_input_per_1m=0.4, output_per_1m=16.0, effective_date="2026-12-27"),
    )
    rep_billed = compare_high_tier_trials(baseline_trials, candidate_trials, pricing_table=table)
    assert rep_billed["candidate_summary"]["total_cost_cny"] is not None
    assert rep_billed["candidate_summary"]["total_cost_cny"] > rep_billed["baseline_summary"]["total_cost_cny"]
    assert rep_billed["cost_delta_cny"] > 0
