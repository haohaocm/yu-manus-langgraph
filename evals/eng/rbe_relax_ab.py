"""
S5-T3 RBE-RELAX 配对对照实验评估器：严格先读（strict） vs 唯一精确命中放宽（relaxed）。

决策门禁：只有当平均步数严格下降（``avg_steps_delta < 0``）且通过率不下降
（``pass_rate_delta >= 0``）且无并发/重复误改时，才返回 ``should_enable=True``。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class RbePairSample:
    """同一道题在 strict 与 relaxed 两种策略下的配对观测结果。"""

    task_id: str
    strict_steps: int
    strict_passed: bool
    relaxed_steps: int
    relaxed_passed: bool
    relaxed_misapplied: int = 0


def evaluate_rbe_relax_ab(samples: Sequence[RbePairSample]) -> dict[str, Any]:
    """
    汇总 RBE-RELAX 配对实验的步数与通过率对比，输出是否建议启用该实验开关的客观结论。

    空样本直接标记 ``insufficient_evidence`` 且 ``should_enable=False``。
    """
    items = list(samples)
    n = len(items)
    if n == 0:
        return {
            "sample_count": 0,
            "verdict": "insufficient_evidence",
            "should_enable": False,
            "reason": "缺少配对样本，保留默认关闭",
        }

    strict_avg_steps = sum(s.strict_steps for s in items) / n
    relaxed_avg_steps = sum(s.relaxed_steps for s in items) / n
    strict_pass_rate = sum(1 for s in items if s.strict_passed) / n
    relaxed_pass_rate = sum(1 for s in items if s.relaxed_passed) / n
    misapplied_total = sum(int(s.relaxed_misapplied) for s in items)

    steps_delta = round(relaxed_avg_steps - strict_avg_steps, 4)
    pass_rate_delta = round(relaxed_pass_rate - strict_pass_rate, 4)

    should_enable = (
        misapplied_total == 0
        and steps_delta < 0
        and pass_rate_delta >= 0
    )
    if misapplied_total > 0:
        verdict = "reject_safety_regression"
        reason = f"出现 {misapplied_total} 次误改，拒绝启用"
    elif pass_rate_delta < 0:
        verdict = "reject_pass_rate_drop"
        reason = f"通过率下降 {pass_rate_delta:+.1%}，保留默认关闭"
    elif steps_delta >= 0:
        verdict = "keep_default_no_step_gain"
        reason = f"平均步数未下降（delta={steps_delta:+.2f}），保留默认关闭"
    else:
        verdict = "candidate_enable"
        reason = f"平均步数下降 {abs(steps_delta):.2f} 且通过率变化 {pass_rate_delta:+.1%}，可考虑启用"

    return {
        "sample_count": n,
        "strict_avg_steps": round(strict_avg_steps, 3),
        "relaxed_avg_steps": round(relaxed_avg_steps, 3),
        "avg_steps_delta": steps_delta,
        "strict_pass_rate": round(strict_pass_rate, 4),
        "relaxed_pass_rate": round(relaxed_pass_rate, 4),
        "pass_rate_delta": pass_rate_delta,
        "misapplied_total": misapplied_total,
        "should_enable": should_enable,
        "verdict": verdict,
        "reason": reason,
        "pairs": [asdict(s) for s in items],
    }


__all__ = ["RbePairSample", "evaluate_rbe_relax_ab"]
