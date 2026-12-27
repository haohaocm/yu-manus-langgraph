"""
S2-T5（IMG-CONTEXT）：多模态模型输入构造、文本投影与视觉预算防护。

核心约束：
1. **仅在视觉调用前**把轻量 ``attachment_refs`` 展开为有序多模态内容块
   （``[{"type": "text", ...}, {"type": "image_url", ...}]``），严格保持多图顺序；
2. 改写（query_rewrite）、规划（plan_clf）、摘要（summarize）、checkpoint、EventLog、
   向量索引与长期记忆只走文本投影（``project_messages_text_only``），绝不落盘原图或 Base64；
3. 大图等比缩放（默认最大边 ``multimodal_model_max_side=1600``），并支持模糊小字时按
   ``crop_box`` 局部裁剪重传；
4. 估算每张图片的视觉 Token 成本，超出视觉预算时抛 ``ImageBudgetExceededError`` 明确提示，
   绝不静默丢图也不影响纯文本预算逻辑。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from langchain_core.messages import BaseMessage, HumanMessage

from app.config import Settings, get_settings
from app.context.token_budget import estimate_messages_tokens
from app.multimodal.contracts import AttachmentRef
from app.multimodal.image_codec import resize_image_for_model
from app.multimodal.store import AttachmentStore, get_attachment_store


class ImageBudgetExceededError(ValueError):
    """图片加文本估算 Token 超出当前模型上下文预算（提示缩图或减图，不静默丢图）。"""

    def __init__(self, message: str, *, estimated_tokens: int, budget_tokens: int) -> None:
        super().__init__(message)
        self.estimated_tokens = estimated_tokens
        self.budget_tokens = budget_tokens


@dataclass(frozen=True)
class PreparedImagePart:
    """单张送模前的处理结果（含实际送模尺寸、估算 Token 与 data URI）。"""

    attachment_id: str
    order: int
    mime_type: str
    orig_width: int
    orig_height: int
    sent_width: int
    sent_height: int
    estimated_tokens: int
    resized: bool
    cropped: bool
    data_url: str


@dataclass(frozen=True)
class PreparedVisionPayload:
    """仅用于当次视觉模型调用的临时多模态消息副本（绝不写回 state/checkpoint）。"""

    messages: list[BaseMessage]
    image_parts: tuple[PreparedImagePart, ...]
    total_image_tokens: int
    total_estimated_tokens: int


def estimate_image_tokens(width: int, height: int) -> int:
    """
    按 512x512 切片近似估算单张图片占用的视觉 Token（不依赖外网 tokenizer）。

    基准 85 + 每块 170，既能反映大图成本又不依赖特定厂商私有算法。
    """
    w = max(1, int(width))
    h = max(1, int(height))
    tiles_w = max(1, (w + 511) // 512)
    tiles_h = max(1, (h + 511) // 512)
    return 85 + 170 * tiles_w * tiles_h


def project_content_to_text(content: Any) -> str:
    """
    将任意消息 ``content`` 投影为纯文本（供改写、规划、摘要、日志与检索）。

    遇到 ``image_url`` / ``image`` 内容块时只输出简短占位，绝不展开 Base64 二进制串。
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        img_idx = 0
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                btype = str(item.get("type") or "").lower()
                if btype in ("image_url", "image", "input_image"):
                    img_idx += 1
                    parts.append(f"[图片#{img_idx}]")
                elif isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return "\n".join(p for p in parts if p)
    return str(content)


def build_vision_content_blocks(
    text: str,
    attachment_refs: Sequence[AttachmentRef | Mapping[str, Any]],
    *,
    owner_id: str = "local",
    thread_id: str | None = None,
    store: AttachmentStore | None = None,
    settings: Settings | None = None,
    max_side: int | None = None,
    crop_boxes: Mapping[str, tuple[int, int, int, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[PreparedImagePart]]:
    """
    将文本与有序 ``attachment_refs`` 构造为视觉模型内容块列表（严格保留原图次序）。

    在入模前完成等比缩放（以及按需对模糊局部做 ``crop_boxes[attachment_id]`` 裁剪），
    原磁盘文件保持只读不变。
    """
    s = settings or get_settings()
    st = store or get_attachment_store()
    limit_side = int(
        max_side if max_side is not None else getattr(s, "multimodal_model_max_side", 1600)
    )
    blocks: list[dict[str, Any]] = []
    if text:
        blocks.append({"type": "text", "text": text})

    ordered_refs = sorted(
        list(attachment_refs),
        key=lambda r: int(r.order if isinstance(r, AttachmentRef) else r.get("order", 0)),
    )
    parts: list[PreparedImagePart] = []
    for idx, ref in enumerate(ordered_refs):
        aid = ref.id if isinstance(ref, AttachmentRef) else str(ref.get("id") or "")
        ref_owner = (
            ref.owner_id
            if isinstance(ref, AttachmentRef)
            else str(ref.get("owner_id") or owner_id or "local")
        )
        ref_tid = (
            ref.thread_id
            if isinstance(ref, AttachmentRef)
            else (str(ref.get("thread_id") or "") or thread_id)
        )
        meta, raw = st.read_bytes(
            aid,
            owner_id=ref_owner,
            thread_id=ref_tid or None,
            settings=s,
        )
        crop = (crop_boxes or {}).get(aid)
        proc_bytes, sw, sh, out_mime = resize_image_for_model(
            raw,
            meta.mime_type,
            meta.width,
            meta.height,
            max_side=limit_side,
            crop_box=crop,
        )
        b64 = base64.b64encode(proc_bytes).decode("ascii")
        data_url = f"data:{out_mime};base64,{b64}"
        img_tokens = estimate_image_tokens(sw, sh)
        parts.append(
            PreparedImagePart(
                attachment_id=aid,
                order=idx,
                mime_type=out_mime,
                orig_width=meta.width,
                orig_height=meta.height,
                sent_width=sw,
                sent_height=sh,
                estimated_tokens=img_tokens,
                resized=(sw != meta.width or sh != meta.height),
                cropped=(crop is not None),
                data_url=data_url,
            )
        )
        blocks.append(
            {
                "type": "image_url",
                "image_url": {"url": data_url},
            }
        )

    return blocks, parts


def prepare_vision_invoke_messages(
    messages: Sequence[BaseMessage],
    attachment_refs: Sequence[AttachmentRef | Mapping[str, Any]],
    *,
    budget_tokens: int | None = None,
    chars_per_token: float = 4.0,
    owner_id: str = "local",
    thread_id: str | None = None,
    store: AttachmentStore | None = None,
    settings: Settings | None = None,
    max_side: int | None = None,
    crop_boxes: Mapping[str, tuple[int, int, int, int]] | None = None,
) -> PreparedVisionPayload:
    """
    构造当次视觉模型调用的临时消息副本（不原地修改任何传入消息或图 state）。

    将 ``attachment_refs`` 注入到最后一条 ``HumanMessage`` 对应的有序多模态内容块中，
    并在 ``budget_tokens`` 给定且超限时显式抛 ``ImageBudgetExceededError``。
    """
    out_msgs = list(messages)
    text_tokens = estimate_messages_tokens(out_msgs, chars_per_token=chars_per_token)
    if not attachment_refs:
        return PreparedVisionPayload(
            messages=out_msgs,
            image_parts=(),
            total_image_tokens=0,
            total_estimated_tokens=text_tokens,
        )

    target_idx = -1
    for i in range(len(out_msgs) - 1, -1, -1):
        if isinstance(out_msgs[i], HumanMessage):
            target_idx = i
            break
    if target_idx < 0:
        out_msgs.append(HumanMessage(content="请分析以下图片附件"))
        target_idx = len(out_msgs) - 1

    orig_msg = out_msgs[target_idx]
    base_text = project_content_to_text(orig_msg.content)
    blocks, parts = build_vision_content_blocks(
        base_text,
        attachment_refs,
        owner_id=owner_id,
        thread_id=thread_id,
        store=store,
        settings=settings,
        max_side=max_side,
        crop_boxes=crop_boxes,
    )
    img_tokens = sum(p.estimated_tokens for p in parts)
    total_tokens = text_tokens + img_tokens
    if budget_tokens is not None and total_tokens > int(budget_tokens):
        raise ImageBudgetExceededError(
            f"多模态输入估算 Token（{total_tokens}，其中图片约 {img_tokens}）超过当前上下文预算 {budget_tokens}；"
            "请减少图片数量、裁剪局部区域或降低分辨率后重试。",
            estimated_tokens=total_tokens,
            budget_tokens=int(budget_tokens),
        )

    out_msgs[target_idx] = HumanMessage(
        content=blocks,
        additional_kwargs=dict(getattr(orig_msg, "additional_kwargs", None) or {}),
    )
    return PreparedVisionPayload(
        messages=out_msgs,
        image_parts=tuple(parts),
        total_image_tokens=img_tokens,
        total_estimated_tokens=total_tokens,
    )
