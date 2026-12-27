"""
S2-T2 / S2-T6（IMG-STORE & IMG-LIFE）：安全图片附件上传、查询、预览、删除与清理 API。

端点一览：
- ``GET /attachments/config``：返回前端配额限制与功能开关；
- ``POST /attachments``（201）：流式限额上传静态 PNG/JPEG/WebP，实解码去元数据后存非公开目录；
- ``GET /attachments``：列出同归属同会话下未删除/未过期的历史附件（支持刷新后追问显式引用）；
- ``GET /attachments/{attachment_id}``：读取单个附件公开元数据（校验归属与会话隔离）；
- ``GET /attachments/{attachment_id}/content``：仅同归属预览缩略图/原图（带 nosniff 与 no-store）；
- ``DELETE /attachments/{attachment_id}``：删除草稿或历史附件（删后旧 ID 永久不可复用）；
- ``POST /attachments/cleanup``：执行过期/已删/孤儿草稿安全清理（跳过活动运行 pin 项）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response

from app.config import get_settings
from app.multimodal.contracts import (
    AttachmentAccessError,
    MultimodalInputError,
    get_attachment_registry,
)
from app.multimodal.image_codec import ImageValidationError
from app.multimodal.store import get_attachment_store

router = APIRouter(prefix="/attachments", tags=["attachments"])


def _resolve_owner(owner_param: str | None, header_owner: str | None) -> str:
    """统一解析当前用户或本地会话归属标识，未传默认 local。"""
    for cand in (owner_param, header_owner):
        text = (cand or "").strip()
        if text:
            return text[:120]
    return "local"


async def _iter_upload_chunks(upload: UploadFile, chunk_size: int = 65536) -> AsyncIterator[bytes]:
    """按固定块大小异步流式读取 UploadFile，避免大文件一次性撑爆内存。"""
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        yield chunk


@router.get("/config")
def attachments_config() -> dict[str, Any]:
    """返回图片上传功能开关与可配置限额，供前端 UI 动态同步校验规则。"""
    s = get_settings()
    return {
        "upload_enabled": bool(s.multimodal_upload_enabled),
        "vision_routing_enabled": bool(s.multimodal_vision_routing_enabled),
        "max_images_per_turn": int(s.multimodal_max_images_per_turn),
        "max_image_bytes": int(s.multimodal_max_image_bytes),
        "max_total_bytes": int(s.multimodal_max_total_bytes),
        "max_pixels": int(s.multimodal_max_pixels),
        "allowed_mime_types": ["image/png", "image/jpeg", "image/webp"],
    }


@router.post("", status_code=201)
async def upload_attachment(
    file: UploadFile = File(...),
    owner_id: str | None = Form(default=None),
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> dict[str, Any]:
    """
    流式限额接收单张静态图片，实解码并剥离元数据后存入非公开目录，返回 201 与元数据。
    """
    s = get_settings()
    owner = _resolve_owner(owner_id, x_session_owner)
    store = get_attachment_store()
    try:
        meta = await store.save_from_async_chunks(
            _iter_upload_chunks(file),
            owner_id=owner,
            filename=file.filename or "",
            settings=s,
        )
    except (ImageValidationError, MultimodalInputError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except AttachmentAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    finally:
        await file.close()

    return {
        "ok": True,
        "attachment": meta.to_public_dict(),
        "id": meta.id,
        "mime_type": meta.mime_type,
        "width": meta.width,
        "height": meta.height,
        "size_bytes": meta.size_bytes,
        "expires_at": meta.expires_at,
    }


@router.get("")
def list_thread_attachments(
    thread_id: str = Query(..., min_length=1),
    owner_id: str | None = Query(default=None),
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> dict[str, Any]:
    """列出同会话且同归属的可显式引用历史附件（供刷新恢复与追问选图）。"""
    owner = _resolve_owner(owner_id, x_session_owner)
    items = get_attachment_registry().list_by_thread(thread_id, owner_id=owner)
    return {
        "ok": True,
        "thread_id": thread_id,
        "attachments": [m.to_public_dict() for m in items],
    }


@router.post("/cleanup")
def cleanup_attachments(
    orphan_older_than_sec: float | None = Query(default=None, ge=0.0),
) -> dict[str, Any]:
    """手动触发过期/已删/孤儿草稿清理作业（自动跳过活动运行 pin 项）。"""
    removed = get_attachment_store().cleanup_reclaimable(
        include_orphan_drafts_older_than_sec=orphan_older_than_sec,
        settings=get_settings(),
    )
    return {"ok": True, "removed_ids": removed, "removed_count": len(removed)}


@router.get("/{attachment_id}")
def get_attachment_meta(
    attachment_id: str,
    owner_id: str | None = Query(default=None),
    thread_id: str | None = Query(default=None),
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> dict[str, Any]:
    """查询单个附件元数据（跨会话/跨归属返回 403，已删/过期返回 410）。"""
    owner = _resolve_owner(owner_id, x_session_owner)
    try:
        meta = get_attachment_registry().get(
            attachment_id,
            owner_id=owner,
            thread_id=thread_id,
        )
    except AttachmentAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "attachment": meta.to_public_dict()}


@router.get("/{attachment_id}/content")
def get_attachment_content(
    attachment_id: str,
    owner_id: str | None = Query(default=None),
    thread_id: str | None = Query(default=None),
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> Response:
    """受控读取附件纯净图片字节供前端预览（校验归属与会话隔离，带 nosniff/no-store）。"""
    owner = _resolve_owner(owner_id, x_session_owner)
    try:
        meta, payload = get_attachment_store().read_bytes(
            attachment_id,
            owner_id=owner,
            thread_id=thread_id,
            settings=get_settings(),
        )
    except AttachmentAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return Response(
        content=payload,
        media_type=meta.mime_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{attachment_id}")
def delete_attachment(
    attachment_id: str,
    owner_id: str | None = Query(default=None),
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> dict[str, Any]:
    """删除草稿或历史附件；删除后旧 ID 永久失效且物理文件安全清理。"""
    owner = _resolve_owner(owner_id, x_session_owner)
    try:
        meta = get_attachment_store().delete(
            attachment_id,
            owner_id=owner,
            settings=get_settings(),
        )
    except AttachmentAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "deleted_id": meta.id, "status": meta.status.value}
