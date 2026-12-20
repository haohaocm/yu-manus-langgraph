"""DEEPSEEK-MODEL：DeepSeek 档案、思考开关字段、分时单价、路由探测档案（离线）。"""

from __future__ import annotations

import pytest

from app.config import get_settings, resolve_model_profile
from app.llm import build_chat_model, build_extra_body, thinking_body
from app.pricing import estimate_cost_cny, lookup_pricing
from app.routing import TierInvoker


def _settings(**update):
    """复制当前配置并覆盖字段，不污染全局缓存。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


def test_deepseek_profiles_share_connection_differ_in_model() -> None:
    """deepseek / deepseek_pro 共用连接字段，模型名分别为 flash / pro，思考风格为 deepseek。"""
    s = _settings()
    flash = resolve_model_profile(s, "deepseek")
    pro = resolve_model_profile(s, " DeepSeek_Pro ")
    assert flash.base_url == pro.base_url == s.deepseek_base_url
    assert flash.model_name == "deepseek-flash"
    assert pro.model_name == "deepseek-v4-pro"
    assert flash.thinking_style == pro.thinking_style == "deepseek"


def test_extra_body_thinking_field_by_style() -> None:
    """DeepSeek 发 thinking.type，百炼发 enable_thinking，local 不发。"""
    s = _settings(deepseek_enable_thinking=False, llm_enable_thinking=True)
    assert build_extra_body(resolve_model_profile(s, "deepseek")) == {"thinking": {"type": "disabled"}}
    assert build_extra_body(resolve_model_profile(s, "cloud")) == {"enable_thinking": True}
    assert build_extra_body(resolve_model_profile(s, "local")) is None
    on = resolve_model_profile(_settings(deepseek_enable_thinking=True), "deepseek")
    assert thinking_body(on, True) == {"thinking": {"type": "enabled"}}


def test_deepseek_thinking_none_sends_nothing() -> None:
    """deepseek_enable_thinking=None 时不发思考字段（交给服务端默认）。"""
    s = _settings(deepseek_enable_thinking=None, deepseek_max_output_tokens=0)
    assert build_extra_body(resolve_model_profile(s, "deepseek")) is None


def test_build_chat_model_deepseek_no_network() -> None:
    """工厂按 deepseek 档案建 ChatOpenAI：模型名与关思考请求体正确（不发请求）。"""
    s = _settings(deepseek_enable_thinking=False)
    m = build_chat_model(s, profile="deepseek")
    assert m.model_name == "deepseek-flash"
    assert m.extra_body == {"thinking": {"type": "disabled"}}


def test_deepseek_pricing_peak_and_idle() -> None:
    """DeepSeek 默认按高峰价；period=idle 取空闲价；其它模型 idle 退回主表。"""
    peak = estimate_cost_cny(
        model="deepseek-flash", input_tokens=1_000_000, cached_input_tokens=400_000,
        output_tokens=100_000,
    )
    # 60万*2 + 40万*0.04 + 10万*8 = 1.2 + 0.016 + 0.8
    assert peak["total_cny"] == pytest.approx(2.016)
    idle = estimate_cost_cny(
        model="deepseek-flash", input_tokens=1_000_000, cached_input_tokens=400_000,
        output_tokens=100_000, period="idle",
    )
    assert idle["total_cny"] == pytest.approx(1.008)
    assert lookup_pricing("qwen4-35b-a3b", period="idle") == lookup_pricing("qwen4-35b-a3b")


def test_deepseek_pro_unpriced_returns_none() -> None:
    """Pro 单价未录入：估算返回 None（报告显示未知，不冒充 0 元）。"""
    assert estimate_cost_cny(model="deepseek-v4-pro", input_tokens=10, output_tokens=10) is None


def test_default_tiers_mid_high_use_deepseek() -> None:
    """默认档位：low→local，mid/high→deepseek；改为 deepseek_pro 只需配置。"""
    inv = TierInvoker(_settings())
    assert inv.route("easy", "reason") == ("low", "local")
    assert inv.route("medium", "reason") == ("mid", "deepseek")
    assert inv.route("hard", "reason") == ("high", "deepseek")
    inv_pro = TierInvoker(_settings(llm_tier_high="deepseek_pro"))
    assert inv_pro.route("hard", "reason") == ("high", "deepseek_pro")


def test_route_profiles_follow_tier_config(monkeypatch) -> None:
    """评测路由探测的档案列表随 LLM_TIER_* 变化（不再写死 local/cloud）。"""
    from evals.eng import run_eng

    monkeypatch.setenv("LLM_TIER_LOW", "local")
    monkeypatch.setenv("LLM_TIER_MID", "deepseek")
    monkeypatch.setenv("LLM_TIER_HIGH", "deepseek_pro")
    get_settings.cache_clear()
    try:
        assert run_eng.route_profiles() == ["deepseek", "deepseek_pro", "local"]
    finally:
        get_settings.cache_clear()
