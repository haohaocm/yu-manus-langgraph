"""RUN-ID R3：/agent/cancel 支持 run_id。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.runtime import cancel_registry as reg

client = TestClient(app)


def setup_function() -> None:
    """用例前清空取消表。"""
    reg.reset_cancel_registry_for_tests()


def test_cancel_by_run_id_only():
    """仅 run_id 可置位该轮旗标。"""
    reg.begin_run("api-t", "api-run-1")
    r = client.get("/agent/cancel", params={"run_id": "api-run-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["run_id"] == "api-run-1"
    assert body["cancelled"] is True
    assert reg.is_cancelled(run_id="api-run-1") is True


def test_cancel_run_does_not_kill_other_active():
    """取消旧 run 后，同 thread 新活跃仍未取消。"""
    reg.begin_run("api-t2", "old")
    reg.begin_run("api-t2", "new")
    r = client.post("/agent/cancel", params={"run_id": "old", "thread_id": "api-t2"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert reg.is_cancelled(run_id="old") is True
    assert reg.is_cancelled(run_id="new") is False
    assert reg.is_cancelled("api-t2") is False


def test_cancel_missing_both_ids():
    """thread_id 与 run_id 皆缺 → ok=False（不再强制 422）。"""
    r = client.get("/agent/cancel")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "missing_thread_or_run_id"
