"""
S1-T1（PRIV-FILTER）：敏感数据处理与多出口防泄漏过滤器。

核心职责：
1. 复用 ``FS-SCOPE``（``app.tools.path_sandbox.read_path_deny_reason``）判定敏感禁读路径，
   并按五大出口分别管控：
   - ``index``（检索入库：切块与索引构建）
   - ``model_input``（进模上下文：发往本地或任意 LLM 的消息）
   - ``outbound``（云端外发：发往外部云端模型的文本与多模态内容）
   - ``log``（事件日志、Trace 与投影导出）
   - ``memory``（长期记忆写入：agent.md / preferences.md）
2. 文本脱敏：识别并替换 API Key、GitHub/AWS/Slack/Google 令牌、JWT、Bearer 头、
   PEM 私钥块、数据库连接串密码及常见敏感配置键值对为 ``[REDACTED:<rule>]``。
3. 图片外发单独授权：文本外发许可不自动等价于图片外发许可，发往外部模型前须显式授权。
4. 纯本地模式门禁：``PRIVACY_LOCAL_ONLY=true`` 时强制禁止云端降级与外部模型请求，
   确保外部请求计数严格为 0。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.config import ModelProfile, Settings, get_settings, resolve_model_profile
from app.tools.path_sandbox import read_path_deny_reason


class PrivacyViolationError(PermissionError):
    """违反数据边界（如纯本地模式尝试访问云端、图片未单独授权外发）时抛出。"""


class PrivacyChannel(str, Enum):
    """受隐私过滤器独立管控的五个数据出口。"""

    INDEX = "index"
    MODEL_INPUT = "model_input"
    OUTBOUND = "outbound"
    LOG = "log"
    MEMORY = "memory"


@dataclass(frozen=True)
class RedactionResult:
    """单次文本脱敏结果：脱敏后文本、替换次数与命中的规则名元组。"""

    text: str
    redaction_count: int
    matched_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageOutboundCheck:
    """图片外发单独授权检查结果。"""

    allowed: bool
    decision: str  # allow / ask / deny
    reason: str
    policy_source: str


# ---------------------------------------------------------------------------
# 敏感文本识别正则（按从长结构到短键值排序，避免局部替换破坏整块识别）
# ---------------------------------------------------------------------------

# 1. PEM 私钥块（跨行）
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)

# 2. 数据库 / 缓存连接串中的内嵌密码（保留协议与主机，只脱敏密码段）
_CONN_URI_SECRET_RE = re.compile(
    r"(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps)://"
    r"[^/\s:@]*:)([^@\s/]+)(@)",
    re.I,
)

# 3. Authorization / Bearer 令牌
_BEARER_TOKEN_RE = re.compile(
    r"(\bBearer\s+)([A-Za-z0-9._\-+/=]{16,})",
    re.I,
)

# 4. 知名厂商与平台固定前缀令牌
_PREFIX_TOKEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "openai_key",
        re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}\b"),
    ),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "aws_access_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ),
    (
        "jwt_token",
        re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
    ),
)

# 5. 常见敏感配置键值对（env / yaml / json / 赋值语句），仅脱敏长度 >= 6 的非占位值
_SECRET_KV_RE = re.compile(
    r"""(?ix)
    (
        (?:"|')?
        (?:
            [A-Z0-9_]*?(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|REFRESH_TOKEN|AUTH_TOKEN|PRIVATE_KEY|CLIENT_SECRET|PASSWORD|PASSWD|TOKEN_SECRET)
        )
        (?:"|')?
        \s*(?:=|:)\s*
        (?:"|')?
    )
    ([^\s"'`,;}\]]{6,})
    """
)

# 视为占位符/已脱敏标记的值，避免重复替换
_SAFE_PLACEHOLDER_RE = re.compile(
    r"^(?:\[REDACTED:[^\]]+\]|<[^>]+>|\*{3,}|xxx+|changeme|placeholder|example|dummy|none|null|true|false)$",
    re.I,
)

# 允许作为非敏感样例文件的 .env 派生名
_ENV_EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist")

# 本地环回主机名集合
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


def is_local_only_mode(settings: Settings | None = None) -> bool:
    """是否处于纯本地模式（严禁任何云端模型请求与云端降级）。"""
    s = settings or get_settings()
    return bool(getattr(s, "privacy_local_only", False))


def is_channel_redaction_enabled(
    channel: PrivacyChannel,
    *,
    settings: Settings | None = None,
) -> bool:
    """判断指定出口是否启用敏感数据脱敏。"""
    s = settings or get_settings()
    if not bool(getattr(s, "privacy_filter_enabled", True)):
        return False
    attr_map = {
        PrivacyChannel.INDEX: "privacy_redact_index",
        PrivacyChannel.MODEL_INPUT: "privacy_redact_model_input",
        PrivacyChannel.OUTBOUND: "privacy_redact_outbound",
        PrivacyChannel.LOG: "privacy_redact_logs",
        PrivacyChannel.MEMORY: "privacy_redact_memory",
    }
    return bool(getattr(s, attr_map[channel], True))


def is_path_blocked_for_channel(
    path: Path | str,
    channel: PrivacyChannel = PrivacyChannel.INDEX,
    *,
    settings: Settings | None = None,
) -> str | None:
    """
    复用 ``FS-SCOPE``（``read_path_deny_reason``）判定路径在指定出口是否应禁止进入。

    额外覆盖 ``.env.*`` 敏感环境文件（放行 ``.env.example`` / ``.sample`` / ``.template``），
    命中返回原因字符串，允许返回 None。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "privacy_filter_enabled", True)):
        return None
    if channel == PrivacyChannel.INDEX and not bool(getattr(s, "privacy_redact_index", True)):
        return None
    resolved = Path(path).resolve()
    reason = read_path_deny_reason(resolved, settings=s)
    if reason:
        return reason
    name = resolved.name.lower()
    if name.startswith(".env.") and not name.endswith(_ENV_EXAMPLE_SUFFIXES):
        return f"sensitive env file {resolved.name!r}"
    return None


def redact_text_with_report(
    text: str,
    *,
    channel: PrivacyChannel = PrivacyChannel.MODEL_INPUT,
    settings: Settings | None = None,
) -> RedactionResult:
    """
    对纯文本执行敏感凭据脱敏，并返回脱敏后的文本与命中统计。

    当总开关或目标出口开关关闭时，原样返回且 ``redaction_count=0``。
    """
    if not text or not isinstance(text, str):
        return RedactionResult(text=text or "", redaction_count=0, matched_rules=())
    if not is_channel_redaction_enabled(channel, settings=settings):
        return RedactionResult(text=text, redaction_count=0, matched_rules=())

    out = text
    total = 0
    rules: list[str] = []

    def _record(rule: str, count: int) -> None:
        nonlocal total
        if count > 0:
            total += count
            if rule not in rules:
                rules.append(rule)

    # 1. PEM 私钥块
    out, n = _PEM_PRIVATE_KEY_RE.subn("[REDACTED:private_key]", out)
    _record("private_key", n)

    # 2. 连接串密码
    def _sub_uri(match: re.Match[str]) -> str:
        secret = match.group(2)
        if _SAFE_PLACEHOLDER_RE.match(secret):
            return match.group(0)
        return f"{match.group(1)}[REDACTED:connection_password]{match.group(3)}"

    out_new = _CONN_URI_SECRET_RE.sub(_sub_uri, out)
    if out_new != out:
        _record("connection_password", out_new.count("[REDACTED:connection_password]") - out.count("[REDACTED:connection_password]"))
        out = out_new

    # 3. Bearer 头
    def _sub_bearer(match: re.Match[str]) -> str:
        token = match.group(2)
        if _SAFE_PLACEHOLDER_RE.match(token):
            return match.group(0)
        return f"{match.group(1)}[REDACTED:bearer_token]"

    out_new = _BEARER_TOKEN_RE.sub(_sub_bearer, out)
    if out_new != out:
        _record("bearer_token", out_new.count("[REDACTED:bearer_token]") - out.count("[REDACTED:bearer_token]"))
        out = out_new

    # 4. 固定前缀密钥与 JWT
    for rule_name, pat in _PREFIX_TOKEN_RULES:
        out, n = pat.subn(f"[REDACTED:{rule_name}]", out)
        _record(rule_name, n)

    # 5. 敏感配置键值赋值（如 API_KEY=... / PASSWORD=...）
    kv_hits = 0

    def _sub_kv(match: re.Match[str]) -> str:
        nonlocal kv_hits
        val = match.group(2)
        if _SAFE_PLACEHOLDER_RE.match(val) or val.startswith("[REDACTED:"):
            return match.group(0)
        # 避免把纯代码表达式如 os.getenv(...) / settings.api_key 误判为明文密钥
        if "(" in val or ")" in val or val.startswith(("settings.", "self.", "os.", "env.")):
            return match.group(0)
        kv_hits += 1
        return f"{match.group(1)}[REDACTED:secret_kv]"

    out = _SECRET_KV_RE.sub(_sub_kv, out)
    _record("secret_kv", kv_hits)

    return RedactionResult(text=out, redaction_count=total, matched_rules=tuple(rules))


def redact_text(
    text: str,
    *,
    channel: PrivacyChannel = PrivacyChannel.MODEL_INPUT,
    settings: Settings | None = None,
) -> str:
    """快捷入口：按指定出口对文本执行敏感信息脱敏并返回脱敏后字符串。"""
    return redact_text_with_report(text, channel=channel, settings=settings).text


def redact_payload(
    value: Any,
    *,
    channel: PrivacyChannel = PrivacyChannel.LOG,
    settings: Settings | None = None,
    _depth: int = 0,
) -> Any:
    """
    递归脱敏任意 JSON 风格数据结构（str / dict / list / tuple），不修改原对象。

    供 EventLog、Trace 落盘与投影导出使用。
    """
    if _depth > 12:
        return value
    if isinstance(value, str):
        return redact_text(value, channel=channel, settings=settings)
    if isinstance(value, dict):
        return {
            k: redact_payload(v, channel=channel, settings=settings, _depth=_depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            redact_payload(v, channel=channel, settings=settings, _depth=_depth + 1)
            for v in value
        ]
    if isinstance(value, tuple):
        return tuple(
            redact_payload(v, channel=channel, settings=settings, _depth=_depth + 1)
            for v in value
        )
    return value


def _redact_message_content(
    content: Any,
    *,
    channel: PrivacyChannel,
    settings: Settings | None,
) -> Any:
    """脱敏单条 LangChain 消息的 content（兼容纯文本与多模态内容块列表）。"""
    if isinstance(content, str):
        return redact_text(content, channel=channel, settings=settings)
    if isinstance(content, list):
        out: list[Any] = []
        for item in content:
            if isinstance(item, str):
                out.append(redact_text(item, channel=channel, settings=settings))
            elif isinstance(item, dict):
                copied = dict(item)
                if isinstance(copied.get("text"), str):
                    copied["text"] = redact_text(
                        copied["text"], channel=channel, settings=settings
                    )
                out.append(copied)
            else:
                out.append(item)
        return out
    return content


def redact_messages(
    messages: list[BaseMessage],
    *,
    channel: PrivacyChannel = PrivacyChannel.MODEL_INPUT,
    settings: Settings | None = None,
) -> list[BaseMessage]:
    """
    返回脱敏后的 LangChain 消息副本列表，不原地改动图状态中的原始消息。

    同时保留每条消息的角色、``tool_calls``、``tool_call_id`` 与 ``additional_kwargs``。
    """
    if not messages or not is_channel_redaction_enabled(channel, settings=settings):
        return list(messages)

    sanitized: list[BaseMessage] = []
    for msg in messages:
        new_content = _redact_message_content(
            getattr(msg, "content", ""), channel=channel, settings=settings
        )
        if isinstance(msg, SystemMessage):
            sanitized.append(
                SystemMessage(
                    content=new_content,
                    additional_kwargs=dict(msg.additional_kwargs or {}),
                    id=msg.id,
                )
            )
        elif isinstance(msg, HumanMessage):
            sanitized.append(
                HumanMessage(
                    content=new_content,
                    additional_kwargs=dict(msg.additional_kwargs or {}),
                    id=msg.id,
                )
            )
        elif isinstance(msg, AIMessage):
            new_tool_calls = (
                redact_payload(msg.tool_calls, channel=channel, settings=settings)
                if msg.tool_calls
                else []
            )
            sanitized.append(
                AIMessage(
                    content=new_content,
                    tool_calls=new_tool_calls,
                    additional_kwargs=dict(msg.additional_kwargs or {}),
                    response_metadata=dict(getattr(msg, "response_metadata", None) or {}),
                    id=msg.id,
                )
            )
        elif isinstance(msg, ToolMessage):
            sanitized.append(
                ToolMessage(
                    content=new_content,
                    name=msg.name,
                    tool_call_id=msg.tool_call_id,
                    additional_kwargs=dict(msg.additional_kwargs or {}),
                    id=msg.id,
                )
            )
        else:
            sanitized.append(msg)
    return sanitized


def _is_loopback_url(url: str) -> bool:
    """判断 base_url 是否指向本机环回地址（用于确认本地端点不产生外网流量）。"""
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def is_local_profile(
    target: str | ModelProfile | None,
    *,
    settings: Settings | None = None,
) -> bool:
    """
    判断目标模型档案是否属于本地端点（不产生云端外发请求）。

    规则：档案名必须为 ``local`` 且其 ``base_url`` 指向环回地址；
    ``cloud`` / ``deepseek`` / ``deepseek_pro`` 或非环回 URL 均视为外部云端。
    """
    s = settings or get_settings()
    if isinstance(target, ModelProfile):
        p = target
    else:
        name = (target or s.llm_profile or "").strip().lower()
        if not (name == "local" or name.startswith("local_")):
            return False
        p = resolve_model_profile(s, profile=name)
    return (p.name == "local" or p.name.startswith("local_")) and _is_loopback_url(p.base_url)


def ensure_profile_allowed(
    target: str | ModelProfile | None,
    *,
    settings: Settings | None = None,
) -> ModelProfile:
    """
    校验当前数据边界是否允许调用指定模型档案；在纯本地模式下阻断一切云端请求。

    若 ``PRIVACY_LOCAL_ONLY=true`` 且目标不是本地环回档案，立刻抛出 ``PrivacyViolationError``，
    保证在创建客户端或发出 HTTP 请求前被拦截（外部请求计数严格为 0）。
    """
    s = settings or get_settings()
    p = (
        target
        if isinstance(target, ModelProfile)
        else resolve_model_profile(s, profile=target)
    )
    if is_local_only_mode(s) and not is_local_profile(p, settings=s):
        raise PrivacyViolationError(
            f"PRIVACY_LOCAL_ONLY=true forbids outbound cloud profile {p.name!r} "
            f"(base_url={p.base_url!r}); cloud fallback is disabled."
        )
    return p


def check_image_outbound_authorization(
    target: str | ModelProfile | None,
    *,
    image_authorized: bool = False,
    settings: Settings | None = None,
    grant_id: str | None = None,
    descriptor: Any = None,
    approval_store: Any = None,
) -> ImageOutboundCheck:
    """
    校验图片数据发往指定模型档案的单独授权状态（文本许可不自动放行图片）。

    规则：
    1. 目标为本地模型档案 → ``allow``（无外部传输）。
    2. 目标为云端/外部模型：
       - 若开启纯本地模式（``PRIVACY_LOCAL_ONLY=true``）→ ``deny``；
       - 若关闭图片外发总许可（``PRIVACY_ALLOW_CLOUD_IMAGES=false``）→ ``deny``；
       - 否则须提供显式 ``image_authorized=True`` 或有效的 S1-T0 绑定审批凭证 ``grant_id``，
         未单独授权返回 ``ask``（要求对图片外发单独确认）。
    """
    s = settings or get_settings()
    p = (
        target
        if isinstance(target, ModelProfile)
        else resolve_model_profile(s, profile=target)
    )
    if is_local_profile(p, settings=s):
        return ImageOutboundCheck(
            allowed=True,
            decision="allow",
            reason=f"local profile {p.name!r} keeps images on localhost",
            policy_source="image_local_profile",
        )

    if is_local_only_mode(s):
        return ImageOutboundCheck(
            allowed=False,
            decision="deny",
            reason=f"PRIVACY_LOCAL_ONLY=true denies sending images to cloud profile {p.name!r}",
            policy_source="local_only_no_outbound",
        )

    if not bool(getattr(s, "privacy_allow_cloud_images", False)):
        return ImageOutboundCheck(
            allowed=False,
            decision="deny",
            reason=(
                f"cloud image outbound disabled (PRIVACY_ALLOW_CLOUD_IMAGES=false) "
                f"for profile {p.name!r}"
            ),
            policy_source="image_outbound_disabled",
        )

    if grant_id and descriptor is not None and approval_store is not None:
        grant, status = approval_store.check_and_consume(
            descriptor, grant_id=grant_id, consume=False
        )
        if grant is not None:
            return ImageOutboundCheck(
                allowed=True,
                decision="allow",
                reason=f"image outbound authorized by grant {grant.grant_id}",
                policy_source=f"image_approval_grant:{grant.grant_id}",
            )
        return ImageOutboundCheck(
            allowed=False,
            decision="ask",
            reason=f"image outbound grant invalid ({status}); separate image approval required",
            policy_source=f"image_outbound_ask:{status}",
        )

    if image_authorized:
        return ImageOutboundCheck(
            allowed=True,
            decision="allow",
            reason=f"explicit image outbound authorization granted for profile {p.name!r}",
            policy_source="image_explicit_authorization",
        )

    return ImageOutboundCheck(
        allowed=False,
        decision="ask",
        reason=(
            f"sending images to external profile {p.name!r} requires separate "
            "image authorization (text consent does not cover images)"
        ),
        policy_source="image_separate_approval_required",
    )
