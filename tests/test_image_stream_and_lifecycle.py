"""
S2-T1 / S2-T3 / S2-T6（IMG-UI / IMG-STREAM / IMG-LIFE）：
POST 流式入口、幂等防重、断线可查询状态、INT-1 网关转发、前端静态契约与会话追问生命周期测试。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.config import get_settings
from app.multimodal.contracts import (
    get_attachment_registry,
    reset_attachment_registry_for_tests,
)
from app.multimodal.image_codec import make_solid_png_bytes
from app.multimodal.store import get_attachment_store, reset_attachment_store_for_tests
from app.runtime.ingress import prepare_ingress
from app.runtime.stream_runs import reset_stream_run_registry_for_tests


@pytest.fixture(autouse=True)
def _clean_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离附件存储、元数据表与流式幂等表。"""
    priv = tmp_path / "priv_stream"
    monkeypatch.setenv("MULTIMODAL_STORAGE_DIR", str(priv))
    get_settings.cache_clear()
    reset_attachment_registry_for_tests()
    reset_attachment_store_for_tests(storage_dir=priv)
    reset_stream_run_registry_for_tests()
    yield priv
    reset_attachment_registry_for_tests()
    reset_stream_run_registry_for_tests()
    get_settings.cache_clear()


def _parse_sse(text: str) -> list[dict[str, Any]]:
    """解析标准 SSE data 行列表。"""
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            if raw:
                events.append(json.loads(raw))
    return events


def test_post_stream_idempotency_model_runs_once_url_clean_and_run_status_queryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /agent/stream：URL 无正文/图片、重复提交同幂等键模型只启动 1 次、可查 run 状态。"""
    model_launches = 0

    def _fake_iter_events(
        user_prompt: str = "",
        *,
        attachment_ids=None,
        owner_id: str = "local",
        thread_id: str | None = None,
        run_id: str | None = None,
        **kwargs: Any,
    ):
        nonlocal model_launches
        model_launches += 1
        ctx = prepare_ingress(
            user_prompt,
            thread_id=thread_id,
            attachment_ids=attachment_ids,
            owner_id=owner_id,
            run_id=run_id,
        )
        yield {
            "type": "start",
            "thread_id": ctx.thread_id,
            "task_id": ctx.thread_id,
            "run_id": ctx.run_id,
            "attachment_ids": list(ctx.attachment_ids),
        }
        yield {"type": "token", "delta": "分析完成"}
        yield {
            "type": "done",
            "thread_id": ctx.thread_id,
            "run_id": ctx.run_id,
            "status": "completed",
            "answer": "分析完成",
            "final_answer": "分析完成",
        }

    monkeypatch.setattr(main_mod, "iter_manus_events", _fake_iter_events)
    store = get_attachment_store()
    m1 = store.save_from_chunks([make_solid_png_bytes(16, 16)], owner_id="u_s3")
    m2 = store.save_from_chunks([make_solid_png_bytes(20, 20)], owner_id="u_s3")

    client = TestClient(main_mod.app)
    body = {
        "message": "看这两张图",
        "attachment_ids": [m2.id, m1.id],
        "owner_id": "u_s3",
        "idempotency_key": "idem-same-001",
    }

    # 首次提交：启动 1 次，响应头带 X-Run-Id 和网关兼容流式头
    r1 = client.post("/agent/stream", json=body)
    assert r1.status_code == 200
    assert r1.request.url.query == b""  # URL 不含任何正文或图片数据
    assert r1.headers.get("content-type", "").startswith("text/event-stream")
    assert r1.headers.get("x-accel-buffering") == "no"
    run_id = r1.headers.get("x-run-id")
    assert run_id
    ev1 = _parse_sse(r1.text)
    assert ev1[0]["type"] == "start"
    assert ev1[0]["attachment_ids"] == [m2.id, m1.id]
    assert ev1[-1]["type"] == "done"
    assert model_launches == 1

    # 重复提交 / 断线重连携带同一 idempotency_key：直接回放，模型仍只启动 1 次！
    r2 = client.post("/agent/stream", json=body)
    assert r2.status_code == 200
    assert r2.headers.get("x-idempotent-replayed") == "true"
    assert r2.headers.get("x-run-id") == run_id
    ev2 = _parse_sse(r2.text)
    assert any(e.get("replayed") is True for e in ev2)
    assert any(e.get("type") == "run_status" for e in ev2)
    assert model_launches == 1

    # 通过 GET /agent/runs/{run_id} 查询可查询运行态
    r_stat = client.get(f"/agent/runs/{run_id}")
    assert r_stat.status_code == 200
    stat = r_stat.json()
    assert stat["run_id"] == run_id
    assert stat["status"] == "completed"
    assert stat["attachment_ids"] == [m2.id, m1.id]
    assert stat["event_count"] >= 3


def test_post_stream_int1_gateway_auth_and_error_before_sse_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INT-1 网关共享密钥保护 POST /agent/stream，空请求 422、越权附件 403。"""
    monkeypatch.setenv("INGRESS_API_KEY", "gw-secret-key")
    get_settings.cache_clear()
    client = TestClient(main_mod.app)

    # 无网关密钥返回 401
    r_unauth = client.post("/agent/stream", json={"message": "hi"})
    assert r_unauth.status_code == 401

    # 携带密钥但空请求返回 422
    r_empty = client.post(
        "/agent/stream",
        json={"message": "", "attachment_ids": []},
        headers={"X-Manus-Key": "gw-secret-key"},
    )
    assert r_empty.status_code == 422

    # 跨会话引用附件在开流前直接返回 403
    store = get_attachment_store()
    m = store.save_from_chunks([make_solid_png_bytes(10, 10)], owner_id="owner_A")
    r_forbid = client.post(
        "/agent/stream",
        json={"message": "看图", "attachment_ids": [m.id], "owner_id": "owner_B"},
        headers={"Authorization": "Bearer gw-secret-key"},
    )
    assert r_forbid.status_code == 403


def test_same_thread_followup_explicit_reference_and_deleted_prompts_reupload() -> None:
    """S2-T6：刷新后同会话显式引用历史图有效；删除后提示重传；另一会话不可借用。"""
    store = get_attachment_store()
    reg = get_attachment_registry()
    client = TestClient(main_mod.app)

    m = store.save_from_chunks([make_solid_png_bytes(18, 18)], owner_id="u_life", filename="err.png")
    # 第一轮绑定到 th-life-1
    prepare_ingress("第一轮看图", thread_id="th-life-1", attachment_ids=[m.id], owner_id="u_life")

    # 刷新页面后通过 GET /attachments?thread_id=th-life-1 取回历史图引用
    r_list = client.get(
        "/attachments",
        params={"thread_id": "th-life-1", "owner_id": "u_life"},
    )
    assert r_list.status_code == 200
    assert [a["id"] for a in r_list.json()["attachments"]] == [m.id]

    # 第二轮同会话显式追问引用上一张图 -> 成功
    ctx2 = prepare_ingress("放大左下角再看下", thread_id="th-life-1", attachment_ids=[m.id], owner_id="u_life")
    assert ctx2.attachment_ids == (m.id,)

    # 不同会话尝试借用 -> 拒绝
    with pytest.raises(Exception):
        prepare_ingress("跨会话偷图", thread_id="th-OTHER", attachment_ids=[m.id], owner_id="u_life")

    # 删除历史图后，再次引用返回 410 并提示 re-upload
    r_del = client.delete(f"/attachments/{m.id}", params={"owner_id": "u_life"})
    assert r_del.status_code == 200
    r_get = client.get(f"/attachments/{m.id}", params={"owner_id": "u_life"})
    assert r_get.status_code == 410
    assert "re-upload" in r_get.json()["detail"].lower()


def test_chat_ui_static_assets_include_image_picker_dnd_paste_and_post_stream() -> None:
    """S2-T1：核查 chat 首页与脚本包含选图/拖放/粘贴/重试/POST SSE 与上传防误发契约。"""
    client = TestClient(main_mod.app)
    html = client.get("/").text
    js = client.get("/static/chat/chat.js").text
    css = client.get("/static/chat/chat.css").text

    for marker in ('id="attachmentBar"', 'id="btnAddImage"', 'id="imageFileInput"', 'id="btnReuseLastImage"'):
        assert marker in html
    for marker in (
        'addEventListener("drop"',
        'addEventListener("paste"',
        'fetch("/agent/stream"',
        "Idempotency-Key",
        "hasUploadingAttachments",
        "uploadAttachmentItem",
        "/attachments/config",
        "__yuChatMultimodal",
    ):
        assert marker in js
    assert ".attachment-bar" in css and ".composer-card.drag-over" in css
