"""
S5-T5 DEEPSEEK-PRO 高档模型对照实验：仅替换 ``high`` 档（``low`` / ``mid`` 档严格锁死不变）。

核心要求：
1. 校验基线与候选配置仅在 ``llm_tier_high`` 上有差异，防止混入其他档位改动；
2. 逐题列出困难题的质量（通过与否）、延迟与账单；
3. 当高档模型缺少已核验带日期单价时，绝不记成 0 元免费——汇总成本标 ``None``（待补单价）并完整输出 token 用量。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from app.config import Settings
from app.pricing import ModelPricing, bill_usage_cny


@dataclass(frozen=True)
class HardTaskTrial:
    """单道困难题在某个 high 档模型配置下的一次试验观测。"""

    task_id: str
    model: str
    passed: bool
    latency_s: float
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    reasoning_tokens: int = 0
    llm_profile: str = "deepseek_pro"


def build_high_tier_swap_settings(
    base: Settings,
    *,
    high_profile: str = "deepseek_pro",
    high_model_name: str | None = None,
) -> Settings:
    """
    基于基线配置生成「仅替换 ``high`` 档」的实验配置，并断言 ``low`` 与 ``mid`` 档位完全不变。
    """
    updates: dict[str, Any] = {"llm_tier_high": high_profile}
    if high_model_name:
        updates["deepseek_pro_model_name"] = high_model_name
    swapped = base.model_copy(update=updates)
    assert swapped.llm_tier_low == base.llm_tier_low
    assert swapped.llm_tier_mid == base.llm_tier_mid
    return swapped


def compare_high_tier_trials(
    baseline_trials: Sequence[HardTaskTrial],
    candidate_trials: Sequence[HardTaskTrial],
    *,
    pricing_table: dict[str, ModelPricing] | None = None,
) -> dict[str, Any]:
    """
    逐题对比基线 ``high`` 档与候选 ``high`` 档（如 ``deepseek-v4-pro``）在困难题上的质量、延迟与成本。

    任意条目单价缺失时，该侧总成本返回 ``None`` 并标明 ``pricing_pending_tasks``，绝不把未知单价按 0 元累加。
    """

    def _summarize_side(trials: Sequence[HardTaskTrial]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        by_task: dict[str, dict[str, Any]] = {}
        pending_tasks: list[str] = []
        known_cost = 0.0
        total_in = 0
        total_cached = 0
        total_out = 0
        passed_n = 0
        latencies: list[float] = []

        for tr in trials:
            bill = bill_usage_cny(
                model=tr.model,
                input_tokens=tr.input_tokens,
                cached_input_tokens=tr.cached_input_tokens,
                output_tokens=tr.output_tokens,
                reasoning_tokens=tr.reasoning_tokens,
                llm_profile=tr.llm_profile,
                pricing_table=pricing_table,
            )
            if bill["billing_status"] == "pricing_pending":
                pending_tasks.append(tr.task_id)
            else:
                known_cost += float(bill["total_cny"] or 0.0)
            total_in += bill["usage"]["input_tokens"]
            total_cached += bill["usage"]["cached_input_tokens"]
            total_out += bill["usage"]["output_tokens"]
            if tr.passed:
                passed_n += 1
            latencies.append(float(tr.latency_s))
            by_task[tr.task_id] = {
                "task_id": tr.task_id,
                "model": tr.model,
                "passed": bool(tr.passed),
                "latency_s": round(float(tr.latency_s), 3),
                "billing_status": bill["billing_status"],
                "cost_cny": bill["total_cny"],
                "cost_display": bill["cost_display"],
                "effective_date": bill["effective_date"],
                "usage": bill["usage"],
            }

        n = len(trials)
        summary = {
            "tasks": n,
            "passed": passed_n,
            "pass_rate": round(passed_n / n, 4) if n else 0.0,
            "avg_latency_s": round(sum(latencies) / n, 3) if n else 0.0,
            "total_input_tokens": total_in,
            "total_cached_input_tokens": total_cached,
            "total_output_tokens": total_out,
            "total_cost_cny": None if pending_tasks else round(known_cost, 6),
            "cost_display": (
                f"待补单价（{len(pending_tasks)} 题缺失单价，仅输出用量）"
                if pending_tasks
                else f"¥{known_cost:.6f}"
            ),
            "pricing_pending_tasks": sorted(pending_tasks),
        }
        return by_task, summary

    base_map, base_sum = _summarize_side(baseline_trials)
    cand_map, cand_sum = _summarize_side(candidate_trials)

    all_ids = sorted(set(base_map) | set(cand_map))
    per_task = [
        {
            "task_id": tid,
            "baseline": base_map.get(tid),
            "candidate": cand_map.get(tid),
        }
        for tid in all_ids
    ]

    return {
        "baseline_summary": base_sum,
        "candidate_summary": cand_sum,
        "pass_rate_delta": round(cand_sum["pass_rate"] - base_sum["pass_rate"], 4),
        "avg_latency_delta_s": round(cand_sum["avg_latency_s"] - base_sum["avg_latency_s"], 3),
        "cost_delta_cny": (
            None
            if base_sum["total_cost_cny"] is None or cand_sum["total_cost_cny"] is None
            else round(cand_sum["total_cost_cny"] - base_sum["total_cost_cny"], 6)
        ),
        "per_task": per_task,
    }


def render_deepseek_pro_markdown(report: dict[str, Any]) -> str:
    """渲染困难题逐题质量、延迟与成本（或待补单价用量）对照 Markdown 表。"""
    lines = [
        "# DEEPSEEK-PRO 高档模型困难题对照表",
        "",
        "| 题目 | 基线通过 / 延迟 / 成本 | 候选通过 / 延迟 / 成本 | 候选输入(缓存)/输出 token |",
        "|---|---|---|---|",
    ]
    for row in report["per_task"]:
        b = row["baseline"]
        c = row["candidate"]
        b_txt = f"{'PASS' if b['passed'] else 'FAIL'} / {b['latency_s']}s / {b['cost_display']}" if b else "-"
        c_txt = f"{'PASS' if c['passed'] else 'FAIL'} / {c['latency_s']}s / {c['cost_display']}" if c else "-"
        u = c["usage"] if c else None
        u_txt = f"{u['input_tokens']}({u['cached_input_tokens']}) / {u['output_tokens']}" if u else "-"
        lines.append(f"| `{row['task_id']}` | {b_txt} | {c_txt} | {u_txt} |")
    return "\n".join(lines) + "\n"


__all__ = [
    "HardTaskTrial",
    "build_high_tier_swap_settings",
    "compare_high_tier_trials",
    "render_deepseek_pro_markdown",
]
