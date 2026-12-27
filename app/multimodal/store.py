"""
S2-T2 / S2-T6（IMG-STORE & IMG-LIFE）：非公开目录附件存储与并发安全清理。

安全设计：
1. 落盘于非公开目录（默认 ``artifacts/private_attachments``，严禁置于 ``app/static``）；
2. 流式限额读取上传字节流，超限立即中止并零残留；
3. 解码失败、伪类型、损坏、动图、超大像素或配额拒绝时保证磁盘零残留；
4. 按随机不可猜 ID 存盘，所有读取/删除强制经过 ``AttachmentMetadataRegistry`` 校验归属与会话隔离；
5. 删除后物理清盘且旧 ID 永久不可复用；活动运行 pin 住的附件不会被并发清理打断读取。
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import AsyncIterable, Iterable
from pathlib import Path

from app.config import Settings, get_settings
from app.multimodal.contracts import (
    AttachmentAccessError,
    AttachmentMeta,
    AttachmentMetadataRegistry,
    MultimodalInputError,
    get_attachment_registry,
)
from app.multimodal.image_codec import ImageValidationError, decode_and_sanitize_image


_MIME_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


class AttachmentStore:
    """非公开目录图片附件存储（与 ``AttachmentMetadataRegistry`` 协同工作）。"""

    def __init__(
        self,
        *,
        storage_dir: Path | None = None,
        registry: AttachmentMetadataRegistry | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._storage_dir_override = storage_dir
        self._registry = registry or get_attachment_registry()
        self._settings = settings
        self._io_lock = threading.RLock()

    def storage_dir(self, settings: Settings | None = None) -> Path:
        """解析并确保非公开附件存储目录存在。"""
        if self._storage_dir_override is not None:
            d = self._storage_dir_override.resolve()
        else:
            s = settings or self._settings or get_settings()
            raw = str(getattr(s, "multimodal_storage_dir", "artifacts/private_attachments"))
            p = Path(raw)
            d = p.resolve() if p.is_absolute() else (Path.cwd() / p).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _safe_file_path(self, storage_key: str, settings: Settings | None = None) -> Path:
        """将存储键解析为存储目录内安全路径，防止路径穿越。"""
        root = self.storage_dir(settings)
        name = Path(storage_key).name
        target = (root / name).resolve()
        if target.parent != root:
            raise AttachmentAccessError("invalid attachment storage key", status_code=400)
        return target

    def save_from_chunks(
        self,
        chunks: Iterable[bytes],
        *,
        owner_id: str = "local",
        filename: str = "",
        settings: Settings | None = None,
        ttl_sec: float | None = None,
    ) -> AttachmentMeta:
        """
        同步流式读取并安全入库一张图片；超限/损坏/动图/伪类型立即拒绝且磁盘零残留。
        """
        s = settings or self._settings or get_settings()
        if not bool(getattr(s, "multimodal_upload_enabled", True)):
            raise MultimodalInputError(
                "attachment upload is disabled by configuration",
                status_code=503,
            )
        max_bytes = int(
            getattr(s, "multimodal_max_image_bytes", 8 * 1024 * 1024)
            or (8 * 1024 * 1024)
        )
        buf = bytearray()
        for part in chunks:
            if not part:
                continue
            if len(buf) + len(part) > max_bytes:
                raise MultimodalInputError(
                    f"image exceeds single-file limit of {max_bytes} bytes",
                    status_code=413,
                )
            buf.extend(part)
        return self._decode_and_commit(
            bytes(buf),
            owner_id=owner_id,
            filename=filename,
            settings=s,
            ttl_sec=ttl_sec,
        )

    async def save_from_async_chunks(
        self,
        chunks: AsyncIterable[bytes],
        *,
        owner_id: str = "local",
        filename: str = "",
        settings: Settings | None = None,
        ttl_sec: float | None = None,
    ) -> AttachmentMeta:
        """
        异步流式限额读取 HTTP 上传流并安全入库；超过单图字节上限立刻中止读取并零残留。
        """
        s = settings or self._settings or get_settings()
        if not bool(getattr(s, "multimodal_upload_enabled", True)):
            raise MultimodalInputError(
                "attachment upload is disabled by configuration",
                status_code=503,
            )
        max_bytes = int(
            getattr(s, "multimodal_max_image_bytes", 8 * 1024 * 1024)
            or (8 * 1024 * 1024)
        )
        buf = bytearray()
        async for part in chunks:
            if not part:
                continue
            if len(buf) + len(part) > max_bytes:
                raise MultimodalInputError(
                    f"image exceeds single-file limit of {max_bytes} bytes",
                    status_code=413,
                )
            buf.extend(part)
        return self._decode_and_commit(
            bytes(buf),
            owner_id=owner_id,
            filename=filename,
            settings=s,
            ttl_sec=ttl_sec,
        )

    def _decode_and_commit(
        self,
        raw_bytes: bytes,
        *,
        owner_id: str,
        filename: str,
        settings: Settings,
        ttl_sec: float | None = None,
    ) -> AttachmentMeta:
        """执行实解码、去元数据、原子落盘与元数据登记；任何失败保证磁盘无残留。"""
        if not raw_bytes:
            raise ImageValidationError("empty upload payload", status_code=400)

        max_pixels = int(getattr(settings, "multimodal_max_pixels", 25_000_000) or 25_000_000)
        max_dim = int(getattr(settings, "multimodal_max_dimension", 8192) or 8192)
        decoded = decode_and_sanitize_image(
            raw_bytes,
            max_pixels=max_pixels,
            max_dimension=max_dim,
        )

        aid = f"att_{uuid.uuid4().hex}"
        ext = _MIME_EXT[decoded.mime_type]
        storage_key = f"{aid}{ext}"
        root = self.storage_dir(settings)
        tmp_path = root / f".tmp_{aid}_{uuid.uuid4().hex[:8]}"
        final_path = root / storage_key
        safe_name = Path(filename or f"{aid}{ext}").name[:120]

        with self._io_lock:
            try:
                # 先登记元数据（包含草稿配额检查），若超配额绝不写盘
                meta = self._registry.register_draft(
                    attachment_id=aid,
                    mime_type=decoded.mime_type,
                    width=decoded.width,
                    height=decoded.height,
                    size_bytes=len(decoded.clean_bytes),
                    owner_id=owner_id,
                    sha256=decoded.sha256,
                    filename=safe_name,
                    storage_key=storage_key,
                    ttl_sec=ttl_sec,
                    settings=settings,
                )
            except Exception:
                raise

            try:
                tmp_path.write_bytes(decoded.clean_bytes)
                os.replace(tmp_path, final_path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                try:
                    final_path.unlink(missing_ok=True)
                except OSError:
                    pass
                self._registry.mark_deleted(aid, owner_id=owner_id)
                raise
            return meta

    def read_bytes(
        self,
        attachment_id: str,
        *,
        owner_id: str = "local",
        thread_id: str | None = None,
        settings: Settings | None = None,
    ) -> tuple[AttachmentMeta, bytes]:
        """在归属/会话/过期/删除全部校验通过后读取纯净图片字节。"""
        meta = self._registry.get(
            attachment_id,
            owner_id=owner_id,
            thread_id=thread_id,
        )
        if not meta.storage_key:
            raise AttachmentAccessError(
                f"attachment {attachment_id!r} has no stored binary payload",
                status_code=404,
            )
        path = self._safe_file_path(meta.storage_key, settings)
        with self._io_lock:
            if not path.is_file():
                raise AttachmentAccessError(
                    f"attachment binary missing for {attachment_id!r}; please re-upload",
                    status_code=410,
                )
            return meta, path.read_bytes()

    def delete(
        self,
        attachment_id: str,
        *,
        owner_id: str = "local",
        settings: Settings | None = None,
    ) -> AttachmentMeta:
        """
        删除草稿或历史附件：立即标 DELETED 使旧 ID 永久不可复用；
        若当前无活动运行 pin 住该附件则立刻物理删除文件，否则交由后续清理作业安全回收。
        """
        meta = self._registry.mark_deleted(attachment_id, owner_id=owner_id)
        if meta.storage_key and not self._registry.is_pinned(meta.id):
            path = self._safe_file_path(meta.storage_key, settings)
            with self._io_lock:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return meta

    def cleanup_reclaimable(
        self,
        *,
        include_orphan_drafts_older_than_sec: float | None = None,
        settings: Settings | None = None,
    ) -> list[str]:
        """
        S2-T6：清理过期、已删除及超龄孤儿草稿附件的物理文件（自动跳过活动运行 pin 住的项）。

        返回本次清理涉及的附件 ID 列表。
        """
        targets = self._registry.collect_expired_or_deleted(
            include_orphan_drafts_older_than_sec=include_orphan_drafts_older_than_sec
        )
        removed: list[str] = []
        with self._io_lock:
            for meta in targets:
                if self._registry.is_pinned(meta.id):
                    continue
                if meta.storage_key:
                    path = self._safe_file_path(meta.storage_key, settings)
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                removed.append(meta.id)
        return removed


_DEFAULT_STORE: AttachmentStore | None = None
_STORE_LOCK = threading.Lock()


def get_attachment_store() -> AttachmentStore:
    """获取进程内单例 ``AttachmentStore``。"""
    global _DEFAULT_STORE
    with _STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = AttachmentStore()
        return _DEFAULT_STORE


def reset_attachment_store_for_tests(*, storage_dir: Path | None = None) -> AttachmentStore:
    """单测辅助：重置单例存储（可指定临时目录避免污染仓库 artifacts）。"""
    global _DEFAULT_STORE
    with _STORE_LOCK:
        _DEFAULT_STORE = AttachmentStore(storage_dir=storage_dir)
        return _DEFAULT_STORE
