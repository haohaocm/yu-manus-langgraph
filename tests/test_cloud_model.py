"""CLOUD-MODEL T0：ModelProfile 配置档案与 resolve_model_profile 解析单测。"""

from __future__ import annotations

import pytest

from app.config import ModelProfile, Settings, get_settings, resolve_model_profile


def _settings(**update) -> Settings:
    """基于当前配置复制并覆盖指定字段，不污染全局缓存。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


def test_default_profile_is_cloud() -> None:
    """默认开关为 cloud，解析结果与现有 OPENAI_* 字段一致。"""
    s = _settings(llm_profile="cloud")
    p = resolve_model_profile(s)
    assert isinstance(p, ModelProfile)
    assert p.name == "cloud"
    assert p.base_url == s.openai_base_url
    assert p.api_key == s.openai_api_key
    assert p.model_name == s.model_name
    assert p.enable_thinking == s.llm_enable_thinking


def test_resolve_local_profile_defaults() -> None:
    """local 档案指向实验室 18000 vLLM，且不带 enable_thinking。"""
    s = _settings(llm_enable_thinking=True)
    p = resolve_model_profile(s, profile="local")
    assert p.name == "local"
    assert p.base_url == "http://127.0.0.1:18000/v1"
    assert p.api_key == "EMPTY"
    assert "Qwen2.5-32B-AWQ" in p.model_name
    assert p.enable_thinking is None
    assert p.context_window == 16384


def test_explicit_profile_overrides_setting() -> None:
    """显式传 profile 覆盖 settings.llm_profile，且忽略大小写与空白。"""
    s = _settings(llm_profile="local")
    assert resolve_model_profile(s).name == "local"
    assert resolve_model_profile(s, profile=" CLOUD ").name == "cloud"


def test_unknown_profile_raises() -> None:
    """未知档案名必须显式抛 ValueError，防止静默用错模型。"""
    s = _settings()
    with pytest.raises(ValueError, match="unknown llm profile"):
        resolve_model_profile(s, profile="gemini")


def test_legacy_openai_fields_backwards_compatible() -> None:
    """老用法只改 OPENAI_BASE_URL / MODEL_NAME 时，cloud 档案直接生效。"""
    s = _settings(
        llm_profile="cloud",
        openai_base_url="https://example.com/v1",
        openai_api_key="sk-test",
        model_name="custom-model",
    )
    p = resolve_model_profile(s)
    assert p.base_url == "https://example.com/v1"
    assert p.api_key == "sk-test"
    assert p.model_name == "custom-model"


# ---------- T1：客户端工厂按 Profile 构建 ----------


def test_factory_builds_distinct_cloud_and_local_clients() -> None:
    """同一份 Settings 下按 profile 分别构造 cloud 与 local 客户端，互不串扰。"""
    from app.llm import build_chat_model

    s = _settings(
        llm_profile="cloud",
        openai_base_url="https://cloud.example/v1",
        openai_api_key="sk-cloud",
        model_name="qwen4-35b-a3b",
        llm_enable_thinking=True,
        llm_max_output_tokens=0,
        local_openai_base_url="http://127.0.0.1:18000/v1",
        local_model_name="/models/Qwen2.5-32B-AWQ",
        local_max_output_tokens=0,
    )
    cloud = build_chat_model(s, profile="cloud")
    local = build_chat_model(s, profile="local")

    assert cloud.openai_api_base == "https://cloud.example/v1"
    assert cloud.model_name == "qwen4-35b-a3b"
    assert cloud.extra_body == {"enable_thinking": True}

    assert local.openai_api_base == "http://127.0.0.1:18000/v1"
    assert local.model_name == "/models/Qwen2.5-32B-AWQ"
    # local 不得带 enable_thinking（vLLM 不认该字段）
    assert not local.extra_body


def test_factory_uses_default_llm_profile_when_omitted() -> None:
    """未传 profile 时跟随 settings.llm_profile。"""
    from app.llm import build_chat_model

    s = _settings(llm_profile="local")
    m = build_chat_model(s)
    assert m.openai_api_base == "http://127.0.0.1:18000/v1"
    assert "Qwen2.5-32B-AWQ" in m.model_name


# ---------- T2：评测报告记录 Profile ----------


def test_eval_report_records_llm_profile() -> None:
    """build_report 与 render_markdown 记录并展示 llm_profile。"""
    from evals.eng.report import build_report, render_markdown

    rep = build_report([], mode="live", repeat=1, model="qwen4-35b-a3b", llm_profile="cloud")
    assert rep["llm_profile"] == "cloud"
    md = render_markdown(rep)
    assert "档案：`cloud`" in md
    assert "模型：`qwen4-35b-a3b`" in md

