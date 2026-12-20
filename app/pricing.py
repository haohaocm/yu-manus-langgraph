"""模型价格估算：按模型单价（元 / 百万 token）把 token 明细换算成人民币（评测与路由统计共用）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelPricing:
    """单个模型的人民币单价（元 / 百万 token）。"""

    input_per_1m: float
    cached_input_per_1m: float
    output_per_1m: float


# 常见云端模型单价表（人民币元 / 百万 token；以 2026-12 阿里云百炼控制台为准）
MODEL_PRICING_CNY: dict[str, ModelPricing] = {
    "qwen4-35b-a3b": ModelPricing(
        input_per_1m=0.4,
        cached_input_per_1m=0.02,
        output_per_1m=2.4,
    ),
    "qwen3-coder-flash": ModelPricing(
        input_per_1m=1.0,
        cached_input_per_1m=0.2,
        output_per_1m=4.0,
    ),
    # DeepSeek 分高峰 / 空闲两档，主表按高峰价（保守），空闲价见 MODEL_PRICING_IDLE_CNY（2026-12 控制台）
    "deepseek-flash": ModelPricing(
        input_per_1m=2.0,
        cached_input_per_1m=0.04,
        output_per_1m=8.0,
    ),
}

# 空闲时段单价（仅有分时定价的模型）；未录入的模型空闲价与主表相同
MODEL_PRICING_IDLE_CNY: dict[str, ModelPricing] = {
    "deepseek-flash": ModelPricing(
        input_per_1m=1.0,
        cached_input_per_1m=0.02,
        output_per_1m=4.0,
    ),
}

_LOCAL_ZERO = ModelPricing(input_per_1m=0.0, cached_input_per_1m=0.0, output_per_1m=0.0)


def lookup_pricing(
    model: str, *, llm_profile: str = "", period: str = "peak"
) -> ModelPricing | None:
    """
    查模型单价：``llm_profile == "local"`` 固定返回 0 元；否则按模型短名查表，未知返回 ``None``。

    ``period="idle"`` 时优先取空闲时段价（没有分时价的模型退回主表）。
    """
    if llm_profile.strip().lower() == "local":
        return _LOCAL_ZERO
    key = (model or "").strip().rsplit("/", 1)[-1].lower()
    if period == "idle" and key in MODEL_PRICING_IDLE_CNY:
        return MODEL_PRICING_IDLE_CNY[key]
    return MODEL_PRICING_CNY.get(key)


def estimate_cost_cny(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    llm_profile: str = "",
    period: str = "peak",
) -> dict[str, Any] | None:
    """
    按单价表把 token 用量拆账为人民币（保留 6 位小数，避免单题微小金额归零）。

    - ``input_tokens`` 为总输入（含缓存命中）；未命中部分 = ``input_tokens - cached_input_tokens``；
    - ``period``：``peak``（默认，保守）或 ``idle``（分时定价模型的空闲价）；
    - 模型不在单价表且非 ``local`` 时返回 ``None``，不抛异常。
    """
    pricing = lookup_pricing(model, llm_profile=llm_profile, period=period)
    if pricing is None:
        return None
    total_in = max(0, int(input_tokens))
    cached = min(max(0, int(cached_input_tokens)), total_in)
    uncached = total_in - cached
    total_out = max(0, int(output_tokens))

    uncached_cny = uncached * pricing.input_per_1m / 1_000_000
    cached_cny = cached * pricing.cached_input_per_1m / 1_000_000
    output_cny = total_out * pricing.output_per_1m / 1_000_000
    total_cny = uncached_cny + cached_cny + output_cny
    hit_rate = (cached / total_in) if total_in > 0 else 0.0

    return {
        "total_cny": round(total_cny, 6),
        "uncached_input_cny": round(uncached_cny, 6),
        "cached_input_cny": round(cached_cny, 6),
        "output_cny": round(output_cny, 6),
        "cache_hit_rate": round(hit_rate, 4),
    }
