"""S2 多模态与图片附件支持包（IMG-CONTRACT / IMG-STORE / IMG-ROUTE / IMG-CONTEXT / IMG-LIFE）。"""

from app.multimodal.contracts import (
    ALLOWED_IMAGE_MIME_TYPES,
    AttachmentAccessError,
    AttachmentMeta,
    AttachmentMetadataRegistry,
    AttachmentRef,
    AttachmentStatus,
    MultimodalInputError,
    NormalizedMultimodalInput,
    build_attachment_placeholder_text,
    get_attachment_registry,
    normalize_multimodal_input,
    reset_attachment_registry_for_tests,
)

__all__ = [
    "ALLOWED_IMAGE_MIME_TYPES",
    "AttachmentAccessError",
    "AttachmentMeta",
    "AttachmentMetadataRegistry",
    "AttachmentRef",
    "AttachmentStatus",
    "MultimodalInputError",
    "NormalizedMultimodalInput",
    "build_attachment_placeholder_text",
    "get_attachment_registry",
    "normalize_multimodal_input",
    "reset_attachment_registry_for_tests",
]
