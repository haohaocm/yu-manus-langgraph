"""
S2-T4（IMG-ROUTE）：视觉模型选择、权限前置校验与目标供应商计费预览。

路由顺序铁律：
1. 先检查功能开关（``MULTIMODAL_VISION_ROUTING_ENABLED``）；
2. 再检查候选档案的**视觉能力 / 格式 / 单次图数上限**（绝不用纯文本模型猜图，绝不静默丢图）；
3. 同时检查 **S1-T1 图片外发权限**（``PRIVACY_LOCAL_ONLY`` + ``check_image_outbound_authorization``）：
   - 拒绝外发时云端请求计数必为 0；
   - 纯本地模式下无本地视觉模型时，显式返回可执行替代建议（改选本地视觉模型或移除附件）；
4. 通过权限与能力校验后，按预算优先选已知最低价（优先本地免费视觉，其次更低单图价格），
   价格未知时显式展示 ``"未知"``，绝不编造金额。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from app.config import ModelProfile, Settings, get_settings, resolve_model_profile
from app.multimodal.contracts import AttachmentRef
from app.security.privacy_filter import (
    check_image_outbound_authorization,
    is_local_only_mode,
    is_local_profile,
)


class VisionRoutingError(RuntimeError):
    """无法为当前带图请求路由到合法视觉模型（拒绝外发、无视觉能力或开关关闭）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 403,
        decision: str = "deny",
        alternatives: Sequence[str] = (),
        vendor_label: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.decision = decision
        self.alternatives = list(alternatives)
        self.vendor_label = vendor_label


@dataclass(frozen=True)
class VisionRouteDecision:
    """视觉模型路由结果（含目标供应商、授权结论、计费展示与可选替代方案）。"""

    allowed: bool
    decision: str  # "allow" | "ask" | "deny"
    reason: str
    policy_source: str
    profile: ModelProfile | None = None
    vendor_label: str = ""
    is_local: bool = False
    image_count: int = 0
    estimated_cost_cny: float | None = None
    price_display: str = "未知"
    alternatives: tuple[str, ...] = ()
    rejected_candidates: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """转为前端发送前预览与日志可序列化字典。"""
        return {
            "allowed": self.allowed,
            "decision": self.decision,
            "reason": self.reason,
            "policy_source": self.policy_source,
            "profile_name": self.profile.name if self.profile else "",
            "model_name": self.profile.model_name if self.profile else "",
            "vendor_label": self.vendor_label,
            "is_local": self.is_local,
            "image_count": self.image_count,
            "estimated_cost_cny": self.estimated_cost_cny,
            "price_display": self.price_display,
            "alternatives": list(self.alternatives),
            "rejected_candidates": list(self.rejected_candidates),
        }


def _format_image_price(profile: ModelProfile, image_count: int) -> tuple[float | None, str]:
    """计算本次带图预估费用；价格未知时严格返回 ``(None, "未知")``。"""
    unit = profile.image_price_per_image_cny
    if unit is None:
        return None, "未知"
    est = round(float(unit) * max(1, int(image_count)), 6)
    if est == 0.0:
        return 0.0, "¥0（本地）"
    return est, f"约 ¥{est:.4f}（{image_count} 张）"


def _candidate_profiles(
    settings: Settings,
    explicit_profiles: Sequence[ModelProfile] | None = None,
    preferred_profile: str | None = None,
) -> list[ModelProfile]:
    """组装去重后的候选档案列表（支持测试注入自定义三类档案）。"""
    if explicit_profiles is not None:
        return list(explicit_profiles)
    names: list[str] = []
    for n in (preferred_profile, "local", settings.llm_profile, "cloud", "deepseek", "deepseek_pro"):
        key = (n or "").strip().lower()
        if key and key not in names:
            names.append(key)
    profiles: list[ModelProfile] = []
    for name in names:
        try:
            profiles.append(resolve_model_profile(settings, profile=name))
        except ValueError:
            continue
    return profiles


def select_vision_profile(
    attachments: Sequence[AttachmentRef | dict[str, Any]],
    *,
    preferred_profile: str | None = None,
    candidate_profiles: Sequence[ModelProfile] | None = None,
    image_authorized: bool = False,
    grant_id: str | None = None,
    descriptor: Any = None,
    approval_store: Any = None,
    budget_cny: float | None = None,
    settings: Settings | None = None,
) -> VisionRouteDecision:
    """
    按「开关 → 能力与格式 → 外发权限 → 预算排序」为带图请求选择目标视觉模型档案。

    - 绝不静默丢图、绝不把图片交给纯文本模型猜图；
    - 拒绝外发或纯本地无视觉模型时给出明确原因与可操作替代选项。
    """
    s = settings or get_settings()
    count = len(attachments)
    if count == 0:
        p = resolve_model_profile(s, profile=preferred_profile)
        return VisionRouteDecision(
            allowed=True,
            decision="allow",
            reason="no image attachments; standard text routing applies",
            policy_source="text_only",
            profile=p,
            vendor_label=p.vendor_label or p.name,
            is_local=is_local_profile(p, settings=s),
            image_count=0,
            estimated_cost_cny=0.0,
            price_display="¥0（纯文本）",
        )

    if not bool(getattr(s, "multimodal_vision_routing_enabled", True)):
        return VisionRouteDecision(
            allowed=False,
            decision="deny",
            reason="视觉路由已由功能开关 MULTIMODAL_VISION_ROUTING_ENABLED=false 关闭，禁止发送图片或静默丢图",
            policy_source="vision_routing_disabled",
            image_count=count,
            alternatives=("remove_attachments",),
        )

    mimes = [
        str(a.mime_type if isinstance(a, AttachmentRef) else a.get("mime_type") or "").lower()
        for a in attachments
    ]
    profiles = _candidate_profiles(
        s,
        explicit_profiles=candidate_profiles,
        preferred_profile=preferred_profile,
    )

    rejected: list[str] = []
    capable: list[ModelProfile] = []
    for p in profiles:
        if not p.supports_vision:
            rejected.append(f"{p.name}:不支持视觉（拒绝用文本模型猜图）")
            continue
        if p.max_images_per_request > 0 and count > p.max_images_per_request:
            rejected.append(f"{p.name}:图数 {count} 超过上限 {p.max_images_per_request}")
            continue
        if p.supported_image_formats:
            bad = [m for m in mimes if m and m not in p.supported_image_formats]
            if bad:
                rejected.append(f"{p.name}:不支持格式 {bad[0]}")
                continue
        capable.append(p)

    # 先按权限过滤：区分「已获允许」与「需单独确认（ask）」与「被拒（deny）」
    allowed_candidates: list[tuple[ModelProfile, str, float | None, str]] = []
    ask_candidates: list[tuple[ModelProfile, str, str, float | None, str]] = []
    local_only = is_local_only_mode(s)

    for p in capable:
        chk = check_image_outbound_authorization(
            p,
            image_authorized=image_authorized,
            settings=s,
            grant_id=grant_id,
            descriptor=descriptor,
            approval_store=approval_store,
        )
        est, price_disp = _format_image_price(p, count)
        if not chk.allowed:
            rejected.append(f"{p.name}:{chk.policy_source}({chk.reason})")
            if chk.decision == "ask":
                ask_candidates.append((p, chk.policy_source, chk.reason, est, price_disp))
            continue
        if budget_cny is not None and est is not None and est > float(budget_cny):
            rejected.append(f"{p.name}:预估费用 ¥{est:.4f} 超过预算 ¥{budget_cny:.4f}")
            continue
        allowed_candidates.append((p, chk.policy_source, est, price_disp))

    if allowed_candidates:
        # 预算优先排序：本机视觉优先（免费且不出本机），其次按已知最低价，最后偏好档案优先
        def _sort_key(item: tuple[ModelProfile, str, float | None, str]) -> tuple[int, int, float, int]:
            prof, _, est_cost, _ = item
            pref_rank = 0 if (preferred_profile and prof.name == preferred_profile) else 1
            local_rank = 0 if is_local_profile(prof, settings=s) else 1
            known_rank = 0 if est_cost is not None else 1
            cost_val = float(est_cost) if est_cost is not None else 999999.0
            return (local_rank, known_rank, cost_val, pref_rank)

        allowed_candidates.sort(key=_sort_key)
        chosen, policy_src, est, price_disp = allowed_candidates[0]
        return VisionRouteDecision(
            allowed=True,
            decision="allow",
            reason=f"selected vision profile {chosen.name!r} ({chosen.vendor_label or chosen.name})",
            policy_source=policy_src,
            profile=chosen,
            vendor_label=chosen.vendor_label or chosen.name,
            is_local=is_local_profile(chosen, settings=s),
            image_count=count,
            estimated_cost_cny=est,
            price_display=price_disp,
            rejected_candidates=tuple(rejected),
        )

    # 无直接放行档案：若存在仅缺「图片单独外发授权」的云端视觉档案，返回 ask + 目标供应商与费用预览
    if ask_candidates and not local_only:
        chosen, policy_src, reason, est, price_disp = ask_candidates[0]
        return VisionRouteDecision(
            allowed=False,
            decision="ask",
            reason=f"图片将发送至「{chosen.vendor_label or chosen.name}」，需单独授权确认（{reason}）",
            policy_source=policy_src,
            profile=chosen,
            vendor_label=chosen.vendor_label or chosen.name,
            is_local=False,
            image_count=count,
            estimated_cost_cny=est,
            price_display=price_disp,
            alternatives=("authorize_image_outbound", "switch_to_local_vision_profile", "remove_attachments"),
            rejected_candidates=tuple(rejected),
        )

    # 纯本地模式无本地视觉模型，或云端被显式禁止，给出可执行替代项
    if local_only:
        return VisionRouteDecision(
            allowed=False,
            decision="deny",
            reason=(
                "当前为纯本地模式（PRIVACY_LOCAL_ONLY=true），且未配置可用本地视觉模型；"
                "已阻止外发云端并拒绝用纯文本模型猜图。请改选本地视觉模型档案或移除图片附件。"
            ),
            policy_source="local_only_no_vision_model",
            image_count=count,
            alternatives=("switch_to_local_vision_profile", "remove_attachments"),
            rejected_candidates=tuple(rejected),
        )

    return VisionRouteDecision(
        allowed=False,
        decision="deny",
        reason="无已授权且具备视觉能力的可用模型档案；已拒绝静默丢图或降级纯文本猜图。",
        policy_source="no_authorized_vision_profile",
        image_count=count,
        alternatives=("authorize_image_outbound", "switch_to_local_vision_profile", "remove_attachments"),
        rejected_candidates=tuple(rejected),
    )
