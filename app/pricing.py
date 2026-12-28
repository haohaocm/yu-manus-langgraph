"""模型价格估算：按带日期的可核验模型单价（元 / 百万 token）把 token 明细换算成人民币（评测与路由统计共用）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_DATE_RE = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?$")


@dataclass(frozen=True)
class ModelPricing:
    """单个模型的人民币单价（元 / 百万 token）及可核验日期与来源元数据。"""

    input_per_1m: float
    cached_input_per_1m: float
    output_per_1m: float
    effective_date: str = ""
    source_note: str = ""


# 常见云端模型单价表（人民币元 / 百万 token；以 2026-12 控制台为准）
MODEL_PRICING_CNY: dict[str, ModelPricing] = {
    "qwen4-35b-a3b": ModelPricing(
        input_per_1m=0.4,
        cached_input_per_1m=0.02,
        output_per_1m=2.4,
        effective_date="2026-12",
        source_note="阿里云百炼控制台",
    ),
    "qwen3-coder-flash": ModelPricing(
        input_per_1m=1.0,
        cached_input_per_1m=0.2,
        output_per_1m=4.0,
        effective_date="2026-12",
        source_note="阿里云百炼控制台",
    ),
    # DeepSeek 分高峰 / 空闲两档，主表按高峰价（保守），空闲价见 MODEL_PRICING_IDLE_CNY（2026-12 控制台）
    "deepseek-flash": ModelPricing(
        input_per_1m=2.0,
        cached_input_per_1m=0.04,
        output_per_1m=8.0,
        effective_date="2026-12",
        source_note="DeepSeek 官方控制台（高峰）",
    ),
}

# 空闲时段单价（仅有分时定价的模型）；未录入的模型空闲价与主表相同
MODEL_PRICING_IDLE_CNY: dict[str, ModelPricing] = {
    "deepseek-flash": ModelPricing(
        input_per_1m=1.0,
        cached_input_per_1m=0.02,
        output_per_1m=4.0,
        effective_date="2026-12",
        source_note="DeepSeek 官方控制台（空闲）",
    ),
}

_LOCAL_ZERO = ModelPricing(
    input_per_1m=0.0,
    cached_input_per_1m=0.0,
    output_per_1m=0.0,
    effective_date="local",
    source_note="本地算力（无云端 API 账单，单独统计 GPU 秒）",
)


def normalize_model_key(model: str) -> str:
    """规范化模型标识短名（去掉路径前缀并转小写）。"""
    return (model or "").strip().rsplit("/", 1)[-1].lower()


def validate_verified_pricing(model: str, pricing: ModelPricing) -> None:
    """
    校验待登记模型单价是否满足 S5-T5 可核验要求：
    模型标识非空、单价非负、且必须带有 ``YYYY-MM`` 或 ``YYYY-MM-DD`` 生效日期。
    """
    if not normalize_model_key(model):
        raise ValueError("model id must be non-empty")
    if (
        pricing.input_per_1m < 0
        or pricing.cached_input_per_1m < 0
        or pricing.output_per_1m < 0
    ):
        raise ValueError("pricing values must be >= 0")
    if not _DATE_RE.match((pricing.effective_date or "").strip()):
        raise ValueError(
            f"effective_date must match YYYY-MM or YYYY-MM-DD, got {pricing.effective_date!r}"
        )


def register_verified_pricing(
    model: str,
    pricing: ModelPricing,
    *,
    registry: dict[str, ModelPricing] | None = None,
) -> dict[str, ModelPricing]:
    """
    在给定价格表（默认不改动全局主表，若未传则返回一个包含主表+新项的新副本）中登记带日期的可核验单价。

    用于实验期临时注入 ``deepseek-v4-pro`` 等带日期官方单价，避免硬编码未核验价格。
    """
    validate_verified_pricing(model, pricing)
    target = dict(MODEL_PRICING_CNY) if registry is None else registry
    target[normalize_model_key(model)] = pricing
    return target


def lookup_pricing(
    model: str,
    *,
    llm_profile: str = "",
    period: str = "peak",
    pricing_table: dict[str, ModelPricing] | None = None,
) -> ModelPricing | None:
    """
    查模型单价：``llm_profile == "local"`` 固定返回 0 元；否则按模型短名查表，未知返回 ``None``。

    ``period="idle"`` 时优先取空闲时段价（没有分时价的模型退回主表）。
    """
    if llm_profile.strip().lower() == "local":
        return _LOCAL_ZERO
    key = normalize_model_key(model)
    if pricing_table is not None and key in pricing_table:
        return pricing_table[key]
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
    pricing_table: dict[str, ModelPricing] | None = None,
) -> dict[str, Any] | None:
    """
    按单价表把 token 用量拆账为人民币（保留 6 位小数，避免单题微小金额归零）。

    - ``input_tokens`` 为总输入（含缓存命中）；未命中部分 = ``input_tokens - cached_input_tokens``；
    - ``period``：``peak``（默认，保守）或 ``idle``（分时定价模型的空闲价）；
    - 模型不在单价表且非 ``local`` 时返回 ``None``，不抛异常、**绝不记成 0 元免费**。
    """
    pricing = lookup_pricing(
        model, llm_profile=llm_profile, period=period, pricing_table=pricing_table
    )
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
        "effective_date": pricing.effective_date,
        "source_note": pricing.source_note,
    }


def bill_usage_cny(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    reasoning_tokens: int = 0,
    llm_profile: str = "",
    period: str = "peak",
    pricing_table: dict[str, ModelPricing] | None = None,
) -> dict[str, Any]:
    """
    S5-T5 完整计费账单接口：区分缓存命中与未命中，未知单价绝不记成 0 元免费。

    返回值状态 ``billing_status``：
    - ``"local_zero_api_fee"``：本地模型，无云端 API 费用（``total_cny=0.0``）；
    - ``"billed"``：已按带日期的可核验单价结算，返回 ``total_cny`` 及分项金额；
    - ``"pricing_pending"``：云端模型单价缺失，``total_cny=None``，仅输出完整 token 用量并标记待补。
    """
    total_in = max(0, int(input_tokens))
    cached = min(max(0, int(cached_input_tokens)), total_in)
    uncached = total_in - cached
    total_out = max(0, int(output_tokens))
    reasoning = max(0, int(reasoning_tokens))

    usage = {
        "input_tokens": total_in,
        "cached_input_tokens": cached,
        "uncached_input_tokens": uncached,
        "output_tokens": total_out,
        "reasoning_tokens": reasoning,
        "cache_hit_rate": round((cached / total_in), 4) if total_in > 0 else 0.0,
    }
    key = normalize_model_key(model)

    if llm_profile.strip().lower() == "local":
        return {
            "model": key,
            "billing_status": "local_zero_api_fee",
            "total_cny": 0.0,
            "cost_display": "¥0.0000（本地算力）",
            "effective_date": "local",
            "source_note": _LOCAL_ZERO.source_note,
            "usage": usage,
            "breakdown": {
                "uncached_input_cny": 0.0,
                "cached_input_cny": 0.0,
                "output_cny": 0.0,
            },
        }

    est = estimate_cost_cny(
        model=model,
        input_tokens=total_in,
        output_tokens=total_out,
        cached_input_tokens=cached,
        llm_profile=llm_profile,
        period=period,
        pricing_table=pricing_table,
    )
    if est is None:
        return {
            "model": key,
            "billing_status": "pricing_pending",
            "total_cny": None,
            "cost_display": "待补单价（仅输出用量）",
            "pending_reason": f"missing_verified_pricing:{key}",
            "effective_date": "",
            "source_note": "",
            "usage": usage,
            "breakdown": None,
        }

    return {
        "model": key,
        "billing_status": "billed",
        "total_cny": est["total_cny"],
        "cost_display": f"¥{est['total_cny']:.6f}",
        "effective_date": est["effective_date"],
        "source_note": est["source_note"],
        "usage": usage,
        "breakdown": {
            "uncached_input_cny": est["uncached_input_cny"],
            "cached_input_cny": est["cached_input_cny"],
            "output_cny": est["output_cny"],
        },
    }
