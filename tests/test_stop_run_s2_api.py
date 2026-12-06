"""STOP-RUN S2：/agent/cancel 置位旗标。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.runtime import cancel_registry as reg

client = TestClient(app)


def setup_function() -> None:
    """用例前清空取消表。"""
    reg.reset_cancel_registry_for_tests()


def test_cancel_get_sets_flag():
    """GET /agent/cancel 后 is_cancelled 为 True。"""
    tid = "api-s2-get"
    assert reg.is_cancelled(tid) is False
    r = client.get("/agent/cancel", params={"thread_id": tid})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "cancel_requested"
    assert body["cancelled"] is True
    assert body["thread_id"] == tid
    assert reg.is_cancelled(tid) is True


def test_cancel_post_idempotent():
    """POST 重复取消仍 ok。"""
    tid = "api-s2-post"
    r1 = client.post("/agent/cancel", params={"thread_id": tid})
    r2 = client.post("/agent/cancel", params={"thread_id": tid})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["ok"] is True
    assert r2.json()["cancelled"] is True


def test_cancel_missing_identity_ok_false():
    """缺 thread_id 与 run_id 时 ok=False（RUN-ID 后允许二选一）。"""
    r = client.get("/agent/cancel")
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert r.json()["status"] == "missing_thread_or_run_id"
