"""INT-1 V0：可选 INGRESS_API_KEY 对 /agent/* 的校验行为。"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    """每个用例前后清 Settings 缓存，避免环境变量串味。"""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    # 测完去掉用例里可能残留的环境键，避免影响同进程后续导入
    os.environ.pop("INGRESS_API_KEY", None)
    get_settings.cache_clear()


def test_empty_key_agent_run_help_ok():
    """未配置密钥时，/agent/run GET 说明接口仍 200（与既有行为一致）。"""
    os.environ.pop("INGRESS_API_KEY", None)
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get("/agent/run")
    assert r.status_code == 200
    assert r.json().get("ok") is True


def test_empty_key_health_ok():
    """未配置密钥时 health 正常。"""
    os.environ.pop("INGRESS_API_KEY", None)
    get_settings.cache_clear()
    client = TestClient(app)
    assert client.get("/health").status_code == 200


def test_with_key_missing_header_401(monkeypatch):
    """配置了密钥但未带头 → 401。"""
    monkeypatch.setenv("INGRESS_API_KEY", "test-secret-v0")
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get("/agent/cancel")
    assert r.status_code == 401
    body = r.json()
    assert body.get("ok") is False
    assert body.get("error") == "unauthorized"


def test_with_key_wrong_header_401(monkeypatch):
    """密钥错误 → 401。"""
    monkeypatch.setenv("INGRESS_API_KEY", "test-secret-v0")
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get("/agent/cancel", headers={"X-Manus-Key": "wrong"})
    assert r.status_code == 401


def test_with_key_x_manus_header_ok(monkeypatch):
    """正确 X-Manus-Key 可通过（cancel 缺参仍 200 JSON）。"""
    monkeypatch.setenv("INGRESS_API_KEY", "test-secret-v0")
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get("/agent/cancel", headers={"X-Manus-Key": "test-secret-v0"})
    assert r.status_code == 200
    assert "ok" in r.json()


def test_with_key_bearer_ok(monkeypatch):
    """Authorization: Bearer 亦可。"""
    monkeypatch.setenv("INGRESS_API_KEY", "test-secret-v0")
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get(
        "/agent/cancel",
        headers={"Authorization": "Bearer test-secret-v0"},
    )
    assert r.status_code == 200


def test_with_key_health_still_open(monkeypatch):
    """有密钥时 /health 仍不要求带头。"""
    monkeypatch.setenv("INGRESS_API_KEY", "test-secret-v0")
    get_settings.cache_clear()
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json().get("status") == "UP"
