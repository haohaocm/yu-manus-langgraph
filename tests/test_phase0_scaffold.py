"""Phase 0: scaffold / config / import smoke tests (no LLM required)."""

import re

from app import __version__
from app.config import Settings, get_settings


def test_version():
    """版本号须为非空 semver（语义化版本）X.Y.Z；不写死具体值，升版本无需改测试。"""
    assert isinstance(__version__, str)
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__), __version__


def test_settings_defaults_from_env():
    get_settings.cache_clear()
    s = get_settings()
    assert isinstance(s, Settings)
    assert s.api_port == 8200
    assert s.max_steps == 10
    assert isinstance(s.mcp_enabled, bool)  # 具体值由 .env 决定（联调时常为 true）
    assert s.openai_base_url.startswith(("http://", "https://"))
    assert s.openai_base_url.rstrip("/").endswith("/v1")
    assert s.openai_api_key


def test_llm_factory_builds_without_network():
    from app.llm import build_chat_model

    get_settings.cache_clear()
    model = build_chat_model()
    assert model.model_name or model.model
