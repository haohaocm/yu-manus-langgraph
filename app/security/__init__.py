"""安全与隐私数据边界模块（S1-T1 PRIV-FILTER）。"""

from app.security.privacy_filter import (
    ImageOutboundCheck,
    PrivacyChannel,
    PrivacyViolationError,
    RedactionResult,
    check_image_outbound_authorization,
    ensure_profile_allowed,
    is_channel_redaction_enabled,
    is_local_only_mode,
    is_local_profile,
    is_path_blocked_for_channel,
    redact_messages,
    redact_payload,
    redact_text,
)

__all__ = [
    "ImageOutboundCheck",
    "PrivacyChannel",
    "PrivacyViolationError",
    "RedactionResult",
    "check_image_outbound_authorization",
    "ensure_profile_allowed",
    "is_channel_redaction_enabled",
    "is_local_only_mode",
    "is_local_profile",
    "is_path_blocked_for_channel",
    "redact_messages",
    "redact_payload",
    "redact_text",
]
