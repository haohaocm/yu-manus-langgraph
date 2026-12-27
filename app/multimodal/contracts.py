"""
S2-T0（IMG-CONTRACT）：图文协议与附件元数据契约。

核心职责：
1. 定义 ``AttachmentMeta``（id、类型/MIME、宽高尺寸、字节大小、SHA-256、归属、状态、
   绑定 thread_id/run_id、过期时间）与仅存图状态的轻引用 ``AttachmentRef``（绝不含原图字节或 Base64）；
2. 提供 ``normalize_multimodal_input(message, attachment_ids)``：
   - 校验 ``message`` 与 ``attachment_ids`` 至少一项非空（全空报错）；
   - 按传入顺序去重并校验单轮附件数量上限；
   - 纯图请求自动生成规范化文本占位说明，使分类器、改写器、规划器与日志不因空文本出错；
3. 提供线程安全 ``AttachmentMetadataRegistry``：
   - 草稿阶段记录归属 ``owner_id``（当前用户或本地会话）与过期时间；
   - 发送阶段校验归属、存在性、未删除、未过期与总字节上限，并按顺序原子绑定到 ``thread_id`` 与 ``run_id``；
   - 支持同会话显式历史引用与活跃运行短期引用计数（供 S2-T6 复用）。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Iterable, Sequence

from app.config import Settings, get_settings

ALLOWED_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)


class AttachmentStatus(str, Enum):
    """附件生命周期状态。"""

    DRAFT = "draft"
    BOUND = "bound"
    DELETED = "deleted"
    EXPIRED = "expired"


class MultimodalInputError(ValueError):
    """图文请求输入不合法（例如消息与附件均为空或超过单轮张数/大小上限）。"""

    def __init__(self, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


class AttachmentAccessError(PermissionError):
    """附件不存在、已删除、已过期或跨会话/跨用户越权访问。"""

    def __init__(self, message: str, *, status_code: int = 403) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class AttachmentMeta:
    """
    单个图片附件的规范元数据（不含原图二进制或 Base64，便于审计与落盘索引）。
    """

    id: str
    mime_type: str
    width: int
    height: int
    size_bytes: int
    expires_at: float
    owner_id: str = "local"
    kind: str = "image"
    sha256: str = ""
    filename: str = ""
    storage_key: str = ""
    status: AttachmentStatus = AttachmentStatus.DRAFT
    thread_id: str = ""
    run_id: str = ""
    created_at: float = field(default_factory=time.time)
    deleted_at: float | None = None
    outbound_authorized: bool = False

    def is_expired(self, *, now: float | None = None) -> bool:
        """判断当前附件是否已超过过期时间。"""
        ts = time.time() if now is None else float(now)
        return ts >= float(self.expires_at)

    def to_ref(self, *, order: int = 0) -> "AttachmentRef":
        """转为可安全写入 LangGraph state、EventLog 与 checkpoint 的轻量引用。"""
        return AttachmentRef(
            id=self.id,
            kind=self.kind,
            mime_type=self.mime_type,
            width=self.width,
            height=self.height,
            size_bytes=self.size_bytes,
            order=order,
            owner_id=self.owner_id,
            thread_id=self.thread_id,
            run_id=self.run_id,
            expires_at=self.expires_at,
            filename=self.filename,
        )

    def to_public_dict(self) -> dict[str, Any]:
        """转为可返回前端/API 的公开元数据字典（不暴露宿主磁盘路径）。"""
        return {
            "id": self.id,
            "kind": self.kind,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "filename": self.filename,
            "owner_id": self.owner_id,
            "status": self.status.value,
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True)
class AttachmentRef:
    """存入图状态与投影日志的附件轻引用（严禁包含任何图像字节或 Base64）。"""

    id: str
    kind: str
    mime_type: str
    width: int
    height: int
    size_bytes: int
    order: int = 0
    owner_id: str = "local"
    thread_id: str = ""
    run_id: str = ""
    expires_at: float = 0.0
    filename: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为仅含轻量字段的字典。"""
        return {
            "id": self.id,
            "kind": self.kind,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "size_bytes": self.size_bytes,
            "order": self.order,
            "owner_id": self.owner_id,
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "expires_at": self.expires_at,
            "filename": self.filename,
        }

    def describe_for_text(self) -> str:
        """生成文本投影描述（供改写、规划、摘要与 Token 估算，不展开原图）。"""
        idx = self.order + 1
        dim = f"{self.width}x{self.height}" if self.width > 0 and self.height > 0 else "unknown"
        kb = max(1, (self.size_bytes + 1023) // 1024)
        return f"[图片#{idx}: id={self.id}, type={self.mime_type}, size={dim}, {kb}KiB]"


@dataclass(frozen=True)
class NormalizedMultimodalInput:
    """经协议校验与规范化后的单轮图文输入。"""

    raw_message: str
    effective_message: str
    attachment_ids: tuple[str, ...]
    image_only: bool


def build_attachment_placeholder_text(
    attachment_ids: Sequence[str],
    refs: Sequence[AttachmentRef] | None = None,
) -> str:
    """
    为「纯图片、无用户输入文字」请求构造稳定非空文本说明。

    供难度分类器、query_rewrite、plan_clf 与日志系统消费，确保纯图不触发空文本错误，
    且绝不引入任何二进制或 Base64 内容。
    """
    n = len(attachment_ids)
    if refs:
        desc = " ".join(r.describe_for_text() for r in refs)
        return f"请查看并分析我发送的 {n} 张图片附件（按顺序）：{desc}"
    return f"请查看并分析我发送的 {n} 张图片附件（ids={','.join(attachment_ids)}）。"


def normalize_multimodal_input(
    message: str | None,
    attachment_ids: Sequence[str] | None = None,
    *,
    max_images: int | None = None,
    settings: Settings | None = None,
) -> NormalizedMultimodalInput:
    """
    校验并规范化一轮请求的 ``message`` 与 ``attachment_ids``：
    - 两者至少一项非空，否则抛 ``MultimodalInputError(status_code=422)``；
    - ``attachment_ids`` 去空白、按原顺序去重；
    - 超过单轮最大张数上限抛 ``MultimodalInputError(status_code=422)``；
    - 若 ``message`` 为空且有附件，则生成规范化占位文本 ``effective_message``。
    """
    s = settings or get_settings()
    limit = int(
        max_images
        if max_images is not None
        else getattr(s, "multimodal_max_images_per_turn", 4)
    )
    limit = max(1, limit)

    text = (message or "").strip()
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in attachment_ids or ():
        aid = str(raw or "").strip()
        if not aid:
            continue
        if aid not in seen:
            seen.add(aid)
            deduped.append(aid)

    if not text and not deduped:
        raise MultimodalInputError(
            "message and attachment_ids cannot both be empty",
            status_code=422,
        )
    if len(deduped) > limit:
        raise MultimodalInputError(
            f"too many attachments in one turn: {len(deduped)} > max {limit}",
            status_code=422,
        )

    image_only = (not text) and bool(deduped)
    effective = text if text else build_attachment_placeholder_text(deduped)
    return NormalizedMultimodalInput(
        raw_message=text,
        effective_message=effective,
        attachment_ids=tuple(deduped),
        image_only=image_only,
    )


class AttachmentMetadataRegistry:
    """
    线程安全的附件元数据、草稿归属、发送绑定与活跃引用计数注册表。

    - 草稿归属当前用户或本地会话（``owner_id``）；
    - 发送时原子校验全部 ``attachment_ids`` 的归属、未删、未过期与总字节上限，
      将草稿绑定到具体 ``thread_id`` 与 ``run_id``；
    - 已绑定到 ``thread_id`` 的附件允许同归属同会话显式追问引用，绝不跨会话串图；
    - 活动运行可持有短期 pin 计数，防止并发清理打断正在读取的推理。
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._lock = threading.RLock()
        self._clock: Callable[[], float] = clock or time.time
        self._items: dict[str, AttachmentMeta] = {}
        self._active_pins: dict[str, int] = {}

    def _now(self) -> float:
        """返回当前时间戳（可注入时钟便于过期单测）。"""
        return float(self._clock())

    def register_draft(
        self,
        *,
        mime_type: str,
        width: int,
        height: int,
        size_bytes: int,
        owner_id: str = "local",
        attachment_id: str | None = None,
        sha256: str = "",
        filename: str = "",
        storage_key: str = "",
        ttl_sec: float | None = None,
        settings: Settings | None = None,
    ) -> AttachmentMeta:
        """登记一个新上传的草稿附件，归属指定 ``owner_id`` 并设置过期时间。"""
        s = settings or get_settings()
        mime = (mime_type or "").strip().lower()
        if mime not in ALLOWED_IMAGE_MIME_TYPES:
            raise MultimodalInputError(
                f"unsupported image mime_type: {mime_type!r}",
                status_code=400,
            )
        if width <= 0 or height <= 0 or size_bytes <= 0:
            raise MultimodalInputError(
                "attachment width, height, and size_bytes must be positive",
                status_code=400,
            )
        owner = (owner_id or "local").strip() or "local"
        now = self._now()
        ttl = float(
            ttl_sec
            if ttl_sec is not None
            else getattr(s, "multimodal_draft_ttl_sec", 3600)
        )
        aid = (attachment_id or f"att_{uuid.uuid4().hex}").strip()

        with self._lock:
            max_drafts = int(getattr(s, "multimodal_max_drafts_per_owner", 32) or 32)
            active_drafts = sum(
                1
                for item in self._items.values()
                if item.owner_id == owner
                and item.status == AttachmentStatus.DRAFT
                and not item.is_expired(now=now)
            )
            if active_drafts >= max_drafts:
                raise MultimodalInputError(
                    f"draft attachment quota exceeded for owner {owner!r} (max={max_drafts})",
                    status_code=429,
                )
            meta = AttachmentMeta(
                id=aid,
                kind="image",
                mime_type=mime,
                width=int(width),
                height=int(height),
                size_bytes=int(size_bytes),
                sha256=sha256,
                filename=filename,
                storage_key=storage_key,
                owner_id=owner,
                status=AttachmentStatus.DRAFT,
                thread_id="",
                run_id="",
                created_at=now,
                expires_at=now + max(1.0, ttl),
            )
            self._items[aid] = meta
            return meta

    def get(
        self,
        attachment_id: str,
        *,
        owner_id: str | None = None,
        thread_id: str | None = None,
        allow_expired: bool = False,
        allow_deleted: bool = False,
    ) -> AttachmentMeta:
        """查询单个附件元数据，并按需强制校验归属、会话隔离与有效状态。"""
        aid = (attachment_id or "").strip()
        now = self._now()
        with self._lock:
            meta = self._items.get(aid)
            if meta is None:
                raise AttachmentAccessError(
                    f"attachment not found: {aid!r}",
                    status_code=404,
                )
            if owner_id is not None:
                want_owner = (owner_id or "local").strip() or "local"
                if meta.owner_id != want_owner:
                    raise AttachmentAccessError(
                        f"attachment {aid!r} does not belong to owner {want_owner!r}",
                        status_code=403,
                    )
            if thread_id is not None and meta.thread_id:
                want_tid = thread_id.strip()
                if want_tid and meta.thread_id != want_tid:
                    raise AttachmentAccessError(
                        f"attachment {aid!r} is bound to another thread",
                        status_code=403,
                    )
            if meta.status == AttachmentStatus.DELETED and not allow_deleted:
                raise AttachmentAccessError(
                    f"attachment {aid!r} has been deleted; please re-upload",
                    status_code=410,
                )
            if meta.is_expired(now=now) and not allow_expired:
                if meta.status != AttachmentStatus.EXPIRED:
                    meta = replace(meta, status=AttachmentStatus.EXPIRED)
                    self._items[aid] = meta
                raise AttachmentAccessError(
                    f"attachment {aid!r} has expired; please re-upload",
                    status_code=410,
                )
            return meta

    def bind_for_run(
        self,
        attachment_ids: Sequence[str],
        *,
        thread_id: str,
        run_id: str,
        owner_id: str = "local",
        settings: Settings | None = None,
    ) -> list[AttachmentRef]:
        """
        发送消息时按传入顺序原子校验并绑定附件到 ``thread_id`` 与 ``run_id``。

        - 草稿态附件：校验归属 ``owner_id``、未过期、未删除，转入 ``BOUND`` 并写入 ``thread_id``/``run_id``，
          延长有效期至 ``multimodal_bound_ttl_sec``；
        - 已绑定到同一 ``thread_id`` 且同 ``owner_id`` 的附件：允许在同会话中显式追问引用，绝不跨会话串图；
        - 任意一条校验失败时整批回滚（不产生半绑定状态）。
        """
        if not attachment_ids:
            return []
        s = settings or get_settings()
        tid = (thread_id or "").strip()
        rid = (run_id or "").strip()
        owner = (owner_id or "local").strip() or "local"
        if not tid or not rid:
            raise MultimodalInputError("thread_id and run_id are required to bind attachments")

        max_total = int(
            getattr(s, "multimodal_max_total_bytes", 20 * 1024 * 1024)
            or (20 * 1024 * 1024)
        )
        bound_ttl = float(getattr(s, "multimodal_bound_ttl_sec", 86400) or 86400)
        now = self._now()

        with self._lock:
            resolved: list[AttachmentMeta] = []
            total_bytes = 0
            for aid in attachment_ids:
                meta = self.get(aid, owner_id=owner)
                if meta.status == AttachmentStatus.BOUND and meta.thread_id and meta.thread_id != tid:
                    raise AttachmentAccessError(
                        f"attachment {aid!r} is already bound to another thread",
                        status_code=403,
                    )
                total_bytes += meta.size_bytes
                resolved.append(meta)

            if total_bytes > max_total:
                raise MultimodalInputError(
                    f"total attachment size {total_bytes} exceeds limit {max_total} bytes",
                    status_code=413,
                )

            refs: list[AttachmentRef] = []
            for idx, meta in enumerate(resolved):
                if meta.status == AttachmentStatus.DRAFT:
                    updated = replace(
                        meta,
                        status=AttachmentStatus.BOUND,
                        thread_id=tid,
                        run_id=rid,
                        expires_at=max(meta.expires_at, now + max(1.0, bound_ttl)),
                    )
                    self._items[meta.id] = updated
                    refs.append(updated.to_ref(order=idx))
                else:
                    # 同会话追问复用：保持历史绑定记录，本轮引用携带当前次序
                    refs.append(replace(meta.to_ref(order=idx), run_id=rid))
            return refs

    def list_by_thread(
        self,
        thread_id: str,
        *,
        owner_id: str = "local",
        include_expired: bool = False,
    ) -> list[AttachmentMeta]:
        """列出某会话下同归属的未删除附件（按创建时间排序，供追问显式引用）。"""
        tid = (thread_id or "").strip()
        owner = (owner_id or "local").strip() or "local"
        now = self._now()
        with self._lock:
            out = [
                item
                for item in self._items.values()
                if item.thread_id == tid
                and item.owner_id == owner
                and item.status != AttachmentStatus.DELETED
                and (include_expired or not item.is_expired(now=now))
            ]
        out.sort(key=lambda m: (m.created_at, m.id))
        return out

    def mark_deleted(
        self,
        attachment_id: str,
        *,
        owner_id: str = "local",
    ) -> AttachmentMeta:
        """将附件标记为已删除（删除后旧 ID 永久不可复用）。"""
        aid = (attachment_id or "").strip()
        owner = (owner_id or "local").strip() or "local"
        now = self._now()
        with self._lock:
            meta = self.get(aid, owner_id=owner, allow_expired=True, allow_deleted=True)
            if meta.status == AttachmentStatus.DELETED:
                return meta
            deleted = replace(meta, status=AttachmentStatus.DELETED, deleted_at=now)
            self._items[aid] = deleted
            return deleted

    def pin(self, attachment_ids: Iterable[str]) -> None:
        """活动运行持有短期引用，阻止并发清理删除正在读取的底层文件。"""
        with self._lock:
            for aid in attachment_ids:
                key = (aid or "").strip()
                if key:
                    self._active_pins[key] = self._active_pins.get(key, 0) + 1

    def unpin(self, attachment_ids: Iterable[str]) -> None:
        """释放活动运行的短期引用计数。"""
        with self._lock:
            for aid in attachment_ids:
                key = (aid or "").strip()
                if not key:
                    continue
                cur = self._active_pins.get(key, 0) - 1
                if cur <= 0:
                    self._active_pins.pop(key, None)
                else:
                    self._active_pins[key] = cur

    def is_pinned(self, attachment_id: str) -> bool:
        """查询附件是否正被活动运行持有短期引用。"""
        with self._lock:
            return self._active_pins.get((attachment_id or "").strip(), 0) > 0

    def collect_expired_or_deleted(
        self,
        *,
        include_orphan_drafts_older_than_sec: float | None = None,
    ) -> list[AttachmentMeta]:
        """
        筛选出可安全清理的过期/已删/孤儿草稿附件（自动跳过正被活跃运行 pin 住的项）。
        """
        now = self._now()
        reclaimable: list[AttachmentMeta] = []
        with self._lock:
            for aid, meta in list(self._items.items()):
                if self._active_pins.get(aid, 0) > 0:
                    continue
                is_orphan = (
                    include_orphan_drafts_older_than_sec is not None
                    and meta.status == AttachmentStatus.DRAFT
                    and (now - meta.created_at) >= float(include_orphan_drafts_older_than_sec)
                )
                if meta.status == AttachmentStatus.DELETED or meta.is_expired(now=now) or is_orphan:
                    if meta.status == AttachmentStatus.DRAFT and (meta.is_expired(now=now) or is_orphan):
                        meta = replace(meta, status=AttachmentStatus.EXPIRED)
                        self._items[aid] = meta
                    reclaimable.append(meta)
        return reclaimable

    def reset_for_tests(self) -> None:
        """单测用：清空所有元数据与引用计数。"""
        with self._lock:
            self._items.clear()
            self._active_pins.clear()


_ATTACHMENT_REGISTRY = AttachmentMetadataRegistry()


def get_attachment_registry() -> AttachmentMetadataRegistry:
    """获取进程内单例 ``AttachmentMetadataRegistry``。"""
    return _ATTACHMENT_REGISTRY


def reset_attachment_registry_for_tests() -> None:
    """单测用：重置单例附件注册表。"""
    _ATTACHMENT_REGISTRY.reset_for_tests()
