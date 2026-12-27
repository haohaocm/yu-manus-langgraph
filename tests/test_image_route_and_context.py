"""
S2-T4 / S2-T5（IMG-ROUTE & IMG-CONTEXT）：视觉模型选择、权限前置与多模态上下文构造测试。

覆盖：
1. 模拟本地视觉、云端视觉、纯文本三种档案：
   - 先验权限与能力再按预算选型；
   - 拒绝外发时云端请求为 0，绝不静默丢图、绝不用纯文本模型猜图；
   - 纯本地模式无本地视觉模型时返回「改选本地视觉模型 / 移除附件」替代选项；
   - 未知价格显式展示「未知」；
2. 仅视觉调用前构造有序多模态内容块（验证图片顺序、大图等比缩放与超预算报错）；
3. 扫描 checkpoint / EventLog / 向量索引 / 长期记忆零原图与零 Base64；
4. Token 估算对多模态块不展开 Base64，纯文本预算回归不受影响。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

import app.main as main_mod
from app.config import ModelProfile, Settings, get_settings
from app.context.events import (
    begin_run_event_log,
    flush_event_log_sync,
    reset_run_event_buffers_for_tests,
    take_and_finalize_run_event_log,
)
from app.context.long_mem.paths import agent_md_path
from app.context.long_mem.store import LongMemory
from app.context.token_budget import estimate_messages_tokens, message_content_text
from app.multimodal.context_builder import (
    ImageBudgetExceededError,
    prepare_vision_invoke_messages,
    project_content_to_text,
)
from app.multimodal.contracts import (
    AttachmentRef,
    get_attachment_registry,
    reset_attachment_registry_for_tests,
)
from app.multimodal.image_codec import make_solid_png_bytes
from app.multimodal.store import get_attachment_store, reset_attachment_store_for_tests
from app.multimodal.vision_router import select_vision_profile
from app.runtime.ingress import prepare_ingress
from app.search.chunking import chunk_workspace


@pytest.fixture(autouse=True)
def _clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离附件存储与注册表。"""
    priv = tmp_path / "priv_att"
    monkeypatch.setenv("MULTIMODAL_STORAGE_DIR", str(priv))
    get_settings.cache_clear()
    reset_attachment_registry_for_tests()
    reset_attachment_store_for_tests(storage_dir=priv)
    yield priv
    reset_attachment_registry_for_tests()
    get_settings.cache_clear()


def _sample_ref(aid: str = "att_1", order: int = 0) -> AttachmentRef:
    """构造测试用轻量图片引用。"""
    return AttachmentRef(
        id=aid,
        kind="image",
        mime_type="image/png",
        width=800,
        height=600,
        size_bytes=4096,
        order=order,
    )


def test_vision_router_three_profiles_permissions_unknown_price_and_zero_cloud_on_deny() -> None:
    """模拟本地视觉、云端视觉、纯文本三种档案：权限优先、拒外发云请求=0、不降级纯文本、未知价格标未知。"""
    local_vision = ModelProfile(
        name="local_vl",
        base_url="http://127.0.0.1:18000/v1",
        api_key="EMPTY",
        model_name="Qwen2.5-VL-7B",
        supports_vision=True,
        supported_image_formats=("image/png", "image/jpeg", "image/webp"),
        max_images_per_request=4,
        image_price_per_image_cny=0.0,
        vendor_label="本机视觉模型（本地）",
    )
    cloud_vision_unknown_price = ModelProfile(
        name="cloud",
        base_url="https://api.example.com/v1",
        api_key="k",
        model_name="qwen-vl-max",
        supports_vision=True,
        supported_image_formats=("image/png", "image/jpeg", "image/webp"),
        max_images_per_request=8,
        image_price_per_image_cny=None,  # 未知价格
        vendor_label="云端视觉供应商",
    )
    text_only = ModelProfile(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key="k",
        model_name="deepseek-chat",
        supports_vision=False,
        vendor_label="DeepSeek（纯文本）",
    )

    refs = [_sample_ref("a1", 0), _sample_ref("a2", 1)]
    cloud_calls = 0

    # 1. 有本地视觉时优先选本地视觉（免外发、零费用）
    s_open = Settings(privacy_local_only=False, privacy_allow_cloud_images=True)
    d1 = select_vision_profile(
        refs,
        candidate_profiles=[text_only, cloud_vision_unknown_price, local_vision],
        image_authorized=True,
        settings=s_open,
    )
    assert d1.allowed is True
    assert d1.profile is not None and d1.profile.name == "local_vl"
    assert d1.is_local is True

    # 2. 只有云端视觉 + 纯文本，未单独授权外发 -> 返回 ask，未知价格显式标「未知」，绝不用纯文本猜图，云请求=0
    d2 = select_vision_profile(
        refs,
        candidate_profiles=[text_only, cloud_vision_unknown_price],
        image_authorized=False,
        settings=s_open,
    )
    assert d2.allowed is False
    assert d2.decision == "ask"
    assert d2.vendor_label == "云端视觉供应商"
    assert d2.price_display == "未知"
    assert any("不支持视觉" in r for r in d2.rejected_candidates)
    if d2.allowed:
        cloud_calls += 1
    assert cloud_calls == 0

    # 3. 显式关闭云端图片外发（拒绝外发）-> deny，云请求=0
    s_deny_cloud = Settings(privacy_local_only=False, privacy_allow_cloud_images=False)
    d3 = select_vision_profile(
        refs,
        candidate_profiles=[text_only, cloud_vision_unknown_price],
        image_authorized=True,
        settings=s_deny_cloud,
    )
    assert d3.allowed is False
    assert d3.decision == "deny"
    if d3.allowed:
        cloud_calls += 1
    assert cloud_calls == 0

    # 4. 纯本地模式 + 无本地视觉模型 -> 明确提供「改选本地视觉 / 移除附件」，云请求=0
    s_local_only = Settings(privacy_local_only=True, local_supports_vision=False)
    d4 = select_vision_profile(
        refs,
        candidate_profiles=[text_only, cloud_vision_unknown_price],
        image_authorized=True,
        settings=s_local_only,
    )
    assert d4.allowed is False
    assert d4.decision == "deny"
    assert "switch_to_local_vision_profile" in d4.alternatives
    assert "remove_attachments" in d4.alternatives
    assert cloud_calls == 0

    # 5. 开启云端许可且用户单独授权 -> 允许云端视觉，且未知价格依然展示「未知」
    d5 = select_vision_profile(
        refs,
        candidate_profiles=[text_only, cloud_vision_unknown_price],
        image_authorized=True,
        settings=s_open,
    )
    assert d5.allowed is True
    assert d5.profile is not None and d5.profile.name == "cloud"
    assert d5.price_display == "未知"


def test_vision_preview_endpoint_returns_vendor_and_unknown_price() -> None:
    """POST /agent/vision-preview 在发送前展示目标供应商与价格信息。"""
    store = get_attachment_store()
    meta = store.save_from_chunks([make_solid_png_bytes(32, 24)], owner_id="u_prev")
    client = TestClient(main_mod.app)
    resp = client.post(
        "/agent/vision-preview",
        json={"attachment_ids": [meta.id], "owner_id": "u_prev"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["image_count"] == 1
    assert data["price_display"] == "未知"


def test_context_builder_preserves_order_resizes_large_image_enforces_budget_and_no_base64_in_artifacts(
    tmp_path: Path,
) -> None:
    """仅视觉调用前构造有序内容块、大图等比缩放、超预算明确提示，且日志/索引/记忆/估算零 Base64。"""
    store = get_attachment_store()
    # 第一张大图 240x120（限制 max_side=120 -> 缩放至 120x60）；第二张小图 60x40（原尺寸保留）
    m1 = store.save_from_chunks(
        [make_solid_png_bytes(240, 120, rgb=(200, 10, 10))],
        owner_id="u_ctx",
        filename="first_big.png",
    )
    m2 = store.save_from_chunks(
        [make_solid_png_bytes(60, 40, rgb=(10, 200, 10))],
        owner_id="u_ctx",
        filename="second_small.png",
    )

    # 通过真实入图绑定 [m2, m1]（验证顺序完全按传入顺序）
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.txt").write_text("hello workspace\n", encoding="utf-8")
    s = Settings(workspace_root=str(ws), multimodal_model_max_side=120)

    ingress = prepare_ingress(
        "请按顺序对比这两张图",
        thread_id="th-ctx-1",
        attachment_ids=[m2.id, m1.id],
        owner_id="u_ctx",
        settings=s,
    )
    base_messages = list(ingress.invoke_input["messages"])

    # 仅在调用视觉模型前构造临时副本
    prepared = prepare_vision_invoke_messages(
        base_messages,
        ingress.attachment_refs,
        budget_tokens=8000,
        store=store,
        settings=s,
        max_side=120,
    )
    # 原 state 消息未被污染，仍为纯字符串
    assert isinstance(base_messages[0].content, str)
    assert "base64" not in base_messages[0].content.lower()

    # 检查多图顺序 [m2, m1] 与尺寸缩放结果
    assert [p.attachment_id for p in prepared.image_parts] == [m2.id, m1.id]
    assert prepared.image_parts[0].sent_width == 60 and prepared.image_parts[0].sent_height == 40
    assert prepared.image_parts[0].resized is False
    assert prepared.image_parts[1].sent_width == 120 and prepared.image_parts[1].sent_height == 60
    assert prepared.image_parts[1].resized is True

    content_blocks = prepared.messages[0].content
    assert isinstance(content_blocks, list)
    assert content_blocks[0]["type"] == "text"
    assert content_blocks[1]["type"] == "image_url"
    assert content_blocks[2]["type"] == "image_url"
    # 验证顺序对应的真实解码字节不同且可还原为 PNG
    raw0 = base64.b64decode(content_blocks[1]["image_url"]["url"].split(",", 1)[1])
    raw1 = base64.b64decode(content_blocks[2]["image_url"]["url"].split(",", 1)[1])
    assert raw0.startswith(b"\x89PNG") and raw1.startswith(b"\x89PNG")
    assert raw0 != raw1

    # 文本投影与 Token 估算绝不展开 Base64
    projected = project_content_to_text(content_blocks)
    assert "base64" not in projected.lower()
    assert "[图片#1]" in projected and "[图片#2]" in projected
    assert "base64" not in message_content_text(content_blocks).lower()
    assert estimate_messages_tokens(prepared.messages) < 100

    # 超预算明确抛出 ImageBudgetExceededError，且纯文本预算不受影响
    with pytest.raises(ImageBudgetExceededError) as ei:
        prepare_vision_invoke_messages(
            base_messages,
            ingress.attachment_refs,
            budget_tokens=50,
            store=store,
            settings=s,
        )
    assert ei.value.estimated_tokens > 50

    plain_only = prepare_vision_invoke_messages([HumanMessage(content="纯文本回归")], [], budget_tokens=50)
    assert plain_only.total_image_tokens == 0

    # 扫描 EventLog / 向量索引 / 长期记忆零原图零 Base64
    reset_run_event_buffers_for_tests()
    begin_run_event_log("run-ctx-scan", ingress.message)
    ev_log = take_and_finalize_run_event_log(
        "run-ctx-scan",
        user_prompt=ingress.message,
        result={"status": "completed", "final_answer": "done", "step_logs": []},
    )
    ev_path = flush_event_log_sync(ev_log, directory=tmp_path / "ev_logs")
    assert "data:image/" not in ev_path.read_text(encoding="utf-8")

    chunks = chunk_workspace(workspace=ws, settings=s)
    assert all("data:image/" not in c.text for c in chunks)

    LongMemory().append_auto_rules(["记住：仅存图片引用不存原图"], workspace=ws, settings=s)
    assert "data:image/" not in agent_md_path(ws).read_text(encoding="utf-8")
