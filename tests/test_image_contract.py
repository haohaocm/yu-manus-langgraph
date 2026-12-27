"""
S2-T0（IMG-CONTRACT）：图文协议与附件元数据契约测试。

覆盖：
1. 纯文本、纯图片、图文混合、多图保序去重与空请求校验；
2. 草稿归属登记、过期/已删除拦截、跨用户/跨会话越权拒绝、发送原子绑定 (thread_id, run_id)；
3. POST /agent/run 空请求返回 422、纯图不触发空文本分类错误、多图顺序保留、旧客户端只传 message 照常工作。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.config import Settings
from app.multimodal.contracts import (
    AttachmentAccessError,
    AttachmentMetadataRegistry,
    AttachmentStatus,
    MultimodalInputError,
    get_attachment_registry,
    normalize_multimodal_input,
    reset_attachment_registry_for_tests,
)
from app.routing.difficulty import classify_difficulty
from app.runtime.ingress import prepare_ingress


@pytest.fixture(autouse=True)
def _reset_registry():
    """确保每个契约用例前后附件注册表干净。"""
    reset_attachment_registry_for_tests()
    yield
    reset_attachment_registry_for_tests()


def test_normalize_multimodal_input_covers_text_image_mixed_order_and_empty() -> None:
    """覆盖纯文本、纯图、图文、多图保序去重与空请求报错。"""
    # 纯文本
    t_only = normalize_multimodal_input("帮我看一下报错", [])
    assert t_only.image_only is False
    assert t_only.effective_message == "帮我看一下报错"
    assert t_only.attachment_ids == ()

    # 纯图片 -> 自动生成非空占位文本，难度分类不报错
    i_only = normalize_multimodal_input("   ", ["att_b", "att_a", "att_b"])
    assert i_only.image_only is True
    assert i_only.attachment_ids == ("att_b", "att_a")
    assert len(i_only.effective_message.strip()) > 0
    verdict = classify_difficulty(i_only.effective_message)
    assert verdict.tier in ("low", "mid", "high")

    # 图文混合 + 多图顺序严格保持
    mixed = normalize_multimodal_input("对比两张截图", ["att_2", "att_1", "att_3"])
    assert mixed.image_only is False
    assert mixed.attachment_ids == ("att_2", "att_1", "att_3")
    assert mixed.effective_message == "对比两张截图"

    # 空请求
    with pytest.raises(MultimodalInputError) as ei:
        normalize_multimodal_input("   ", ["", "  "])
    assert ei.value.status_code == 422

    # 超过单轮最大张数上限
    with pytest.raises(MultimodalInputError) as ei2:
        normalize_multimodal_input("多图", ["a1", "a2", "a3", "a4", "a5"], max_images=4)
    assert ei2.value.status_code == 422


def test_draft_ownership_expiry_and_atomic_bind_to_thread_and_run() -> None:
    """草稿归属当前会话，发送绑定 (thread_id, run_id)，跨归属/过期/已删均被拒绝。"""
    now = [1000.0]
    reg = AttachmentMetadataRegistry(clock=lambda: now[0])

    a1 = reg.register_draft(
        mime_type="image/png",
        width=800,
        height=600,
        size_bytes=4096,
        owner_id="user_alpha",
        ttl_sec=60.0,
    )
    a2 = reg.register_draft(
        mime_type="image/jpeg",
        width=640,
        height=480,
        size_bytes=2048,
        owner_id="user_alpha",
        ttl_sec=60.0,
    )
    assert a1.status == AttachmentStatus.DRAFT
    assert a1.thread_id == "" and a1.run_id == ""

    # 跨用户读取/绑定被拒绝
    with pytest.raises(AttachmentAccessError) as ei:
        reg.bind_for_run([a1.id], thread_id="th-1", run_id="run-1", owner_id="user_beta")
    assert ei.value.status_code == 403

    # 正常按指定顺序 [a2, a1] 绑定至 thread 与 run
    refs = reg.bind_for_run(
        [a2.id, a1.id],
        thread_id="th-1",
        run_id="run-1",
        owner_id="user_alpha",
    )
    assert [r.id for r in refs] == [a2.id, a1.id]
    assert [r.order for r in refs] == [0, 1]
    bound_a1 = reg.get(a1.id, owner_id="user_alpha")
    assert bound_a1.status == AttachmentStatus.BOUND
    assert bound_a1.thread_id == "th-1"
    assert bound_a1.run_id == "run-1"

    # 跨 thread 借用已绑定附件被拒绝
    with pytest.raises(AttachmentAccessError) as ei_th:
        reg.bind_for_run([a1.id], thread_id="th-OTHER", run_id="run-2", owner_id="user_alpha")
    assert ei_th.value.status_code == 403

    # 过期草稿拒绝使用
    a_exp = reg.register_draft(
        mime_type="image/webp",
        width=100,
        height=100,
        size_bytes=512,
        owner_id="user_alpha",
        ttl_sec=5.0,
    )
    now[0] += 10.0
    with pytest.raises(AttachmentAccessError) as ei_exp:
        reg.bind_for_run([a_exp.id], thread_id="th-1", run_id="run-3", owner_id="user_alpha")
    assert ei_exp.value.status_code == 410

    # 已删除附件不可复用
    reg.mark_deleted(a2.id, owner_id="user_alpha")
    with pytest.raises(AttachmentAccessError) as ei_del:
        reg.bind_for_run([a2.id], thread_id="th-1", run_id="run-4", owner_id="user_alpha")
    assert ei_del.value.status_code == 410


def test_prepare_ingress_binds_attachments_and_keeps_only_light_refs() -> None:
    """prepare_ingress 绑定草稿并只在 state 中保留轻量引用（无原图/Base64）。"""
    reg = AttachmentMetadataRegistry()
    m1 = reg.register_draft(
        mime_type="image/png", width=320, height=200, size_bytes=1200, owner_id="sess_1"
    )
    m2 = reg.register_draft(
        mime_type="image/jpeg", width=640, height=400, size_bytes=2400, owner_id="sess_1"
    )
    ctx = prepare_ingress(
        "",
        thread_id="th-img-1",
        attachment_ids=[m2.id, m1.id],
        owner_id="sess_1",
        attachment_registry=reg,
        settings=Settings(),
    )
    assert ctx.image_only is True
    assert ctx.attachment_ids == (m2.id, m1.id)
    assert [r["id"] for r in ctx.attachment_refs] == [m2.id, m1.id]
    assert [r["order"] for r in ctx.attachment_refs] == [0, 1]
    assert len(ctx.message.strip()) > 0
    assert "base64" not in str(ctx.invoke_input).lower()
    assert ctx.invoke_input["attachment_refs"] == ctx.attachment_refs
    # 绑定状态已落到实际 thread 与 run
    assert reg.get(m1.id, owner_id="sess_1").run_id == ctx.run_id
    assert reg.get(m2.id, owner_id="sess_1").thread_id == "th-img-1"


def test_post_agent_run_contract_422_empty_image_only_multi_order_and_legacy_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API 契约：空请求 422、纯图成功、多图保序、跨归属 403、旧纯文本客户端照常工作。"""
    captured_calls: list[dict[str, Any]] = []

    def _fake_run_manus(
        user_prompt: str = "",
        *,
        attachment_ids=None,
        owner_id: str = "local",
        thread_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # 复用真实 prepare_ingress 验证归属与顺序绑定，不调真实 LLM
        ctx = prepare_ingress(
            user_prompt,
            thread_id=thread_id,
            attachment_ids=attachment_ids,
            owner_id=owner_id,
        )
        captured_calls.append(
            {
                "raw_prompt": user_prompt,
                "effective_message": ctx.message,
                "attachment_ids": list(ctx.attachment_ids),
                "image_only": ctx.image_only,
            }
        )
        # 确认纯图不触发难度分类空文本错误
        verdict = classify_difficulty(ctx.message)
        assert verdict.tier in ("low", "mid", "high")
        return {
            "answer": "ok",
            "final_answer": "ok",
            "status": "completed",
            "end_reason": "done",
            "verification": "not_required",
            "verification_reason": "",
            "steps": 1,
            "step_logs": [],
            "thread_id": ctx.thread_id,
            "task_id": ctx.thread_id,
            "run_id": ctx.run_id,
            "attachment_ids": list(ctx.attachment_ids),
        }

    monkeypatch.setattr(main_mod, "run_manus", _fake_run_manus)
    client = TestClient(main_mod.app)

    # 1. 空请求 / 仅空白均返回 422
    r_empty = client.post("/agent/run", json={})
    assert r_empty.status_code == 422
    r_blank = client.post("/agent/run", json={"message": "   ", "attachment_ids": []})
    assert r_blank.status_code == 422

    # 2. 旧客户端仅传 message 照常工作
    r_legacy = client.post("/agent/run", json={"message": "你好"})
    assert r_legacy.status_code == 200
    assert r_legacy.json()["answer"] == "ok"
    assert r_legacy.json()["attachment_ids"] == []

    # 3. 纯图 + 多图顺序（草稿先登记）
    reg = get_attachment_registry()
    d1 = reg.register_draft(mime_type="image/png", width=200, height=100, size_bytes=800, owner_id="u1")
    d2 = reg.register_draft(mime_type="image/jpeg", width=400, height=300, size_bytes=900, owner_id="u1")
    r_img = client.post(
        "/agent/run",
        json={"message": "", "attachment_ids": [d2.id, d1.id], "owner_id": "u1"},
    )
    assert r_img.status_code == 200
    body = r_img.json()
    assert body["attachment_ids"] == [d2.id, d1.id]
    assert captured_calls[-1]["image_only"] is True
    assert captured_calls[-1]["attachment_ids"] == [d2.id, d1.id]

    # 4. 跨归属访问返回 403
    r_forbid = client.post(
        "/agent/run",
        json={"message": "偷看", "attachment_ids": [d1.id], "owner_id": "u2"},
    )
    assert r_forbid.status_code == 403
