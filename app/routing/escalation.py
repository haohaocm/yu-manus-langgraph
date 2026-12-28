"""
S5-T1 ROUTE-AUTO：仅基于运行期可见信号的自动升档控制器。

严格约束：
1. 决策输入 ``VisibleEscalationSignals`` 在类型与字段层面完全屏蔽隐藏评分（hidden grade），
   仅消费可见工具失败数、运行期自检/验证结果、停滞标记与剩余预算；
2. 每次升档前必须通过 S1-T1 数据边界校验（``ensure_profile_allowed``），纯本地模式严禁升档至云端；
3. 记录每次决策（含是否升档、原因、目标档案、预估与累计费用），默认关闭由配置开关控制。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.config import Settings, get_settings
from app.routing.difficulty import DifficultyVerdict, classify_difficulty
from app.routing.tiers import Tier, parse_difficulty, tier_to_profile
from app.security.privacy_filter import PrivacyViolationError, ensure_profile_allowed, is_local_profile

_TIER_LADDER: tuple[Tier, ...] = ("low", "mid", "high")


@dataclass(frozen=True)
class VisibleEscalationSignals:
    """
    运行期可见升档信号（刻意不包含任何隐藏评分或测试答案字段）。

    - ``visible_tool_failures``：本档连续或累计可见工具报错次数；
    - ``verification_status``：运行期自身验证状态（``passed`` / ``failed`` / ``unverified`` / ``""``）；
    - ``stagnated``：S4-T3 预算/停滞守卫报告的停滞标记；
    - ``spent_cost_cny``：本次运行已花费的人民币金额；
    - ``remaining_budget_cny``：剩余可用预算（``None`` 表示未配置硬上限）；
    - ``estimated_next_cost_cny``：升档后下一轮预估新增费用（CNY）。
    """

    visible_tool_failures: int = 0
    verification_status: str = ""
    stagnated: bool = False
    spent_cost_cny: float = 0.0
    remaining_budget_cny: float | None = None
    estimated_next_cost_cny: float = 0.0


@dataclass(frozen=True)
class AutoEscalationPolicy:
    """自动升档阈值与硬上限策略。"""

    tool_failure_threshold: int = 2
    escalate_on_verification_failed: bool = True
    escalate_on_stagnation: bool = True
    max_escalations: int = 2
    max_tier: Tier = "high"


@dataclass(frozen=True)
class EscalationDecision:
    """单次自动升档评估的完整审计记录。"""

    step: int
    from_tier: Tier
    to_tier: Tier
    from_profile: str
    to_profile: str
    escalated: bool
    reason: str
    estimated_cost_cny: float
    remaining_budget_cny: float | None
    signals: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典，便于写入评测或 trace 报告。"""
        return asdict(self)


def next_tier(current: Tier, *, max_tier: Tier = "high") -> Tier | None:
    """返回当前档位的下一高档；若已达到或超过 ``max_tier`` 则返回 ``None``。"""
    cur = parse_difficulty(current)
    cap = parse_difficulty(max_tier)
    cur_idx = _TIER_LADDER.index(cur)
    cap_idx = _TIER_LADDER.index(cap)
    if cur_idx >= cap_idx or cur_idx + 1 >= len(_TIER_LADDER):
        return None
    return _TIER_LADDER[cur_idx + 1]


class AutoEscalationController:
    """
    S5-T1 运行期自动升档状态机（每次任务运行一个实例）。

    初始档位来自真实可见分类器 ``classify_difficulty(prompt)``（或显式 ``initial_tier``），
    运行中每步调用 :meth:`evaluate` 根据可见失败、验证结果、剩余预算与数据外发权限决定是否升档。
    """

    def __init__(
        self,
        *,
        prompt: str = "",
        initial_tier: Tier | None = None,
        policy: AutoEscalationPolicy | None = None,
        settings: Settings | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.policy = policy or AutoEscalationPolicy()
        self.enabled = (
            bool(getattr(self.settings, "route_auto_escalation_enabled", False))
            if enabled is None
            else bool(enabled)
        )
        self.initial_verdict: DifficultyVerdict | None = (
            None if initial_tier is not None else classify_difficulty(prompt)
        )
        self.current_tier: Tier = (
            parse_difficulty(initial_tier)
            if initial_tier is not None
            else self.initial_verdict.tier  # type: ignore[union-attr]
        )
        self.decisions: list[EscalationDecision] = []
        self._escalations_done = 0

    def _raw_target_profile(self, tier: Tier) -> str:
        """读取配置表里该档位对应的原始目标档案（跳过 privacy_local_only 折叠，以便明确审计阻断原因）。"""
        mapping = {
            "low": self.settings.llm_tier_low,
            "mid": self.settings.llm_tier_mid,
            "high": self.settings.llm_tier_high,
        }
        return mapping[tier].strip().lower()

    def _trigger_reason(self, signals: VisibleEscalationSignals) -> str:
        """判断是否满足可见升档触发条件；不满足返回空串。"""
        ver = (signals.verification_status or "").strip().lower()
        if ver == "passed":
            return ""
        if self.policy.escalate_on_verification_failed and ver == "failed":
            return "visible_verification_failed"
        if self.policy.escalate_on_stagnation and signals.stagnated:
            return "visible_stagnation"
        if signals.visible_tool_failures >= self.policy.tool_failure_threshold:
            return f"visible_tool_failures>={self.policy.tool_failure_threshold}"
        return ""

    def evaluate(
        self,
        signals: VisibleEscalationSignals,
        *,
        step: int = 0,
    ) -> EscalationDecision:
        """
        基于本步可见信号评估是否升档，并记录不可变的 ``EscalationDecision``。

        仅接受 ``VisibleEscalationSignals``；任何外层隐藏评分都不得传入或影响此函数。
        """
        from_tier = self.current_tier
        from_profile = tier_to_profile(from_tier, self.settings)
        sig_dict = asdict(signals)

        if not self.enabled:
            dec = EscalationDecision(
                step=step,
                from_tier=from_tier,
                to_tier=from_tier,
                from_profile=from_profile,
                to_profile=from_profile,
                escalated=False,
                reason="auto_escalation_disabled",
                estimated_cost_cny=0.0,
                remaining_budget_cny=signals.remaining_budget_cny,
                signals=sig_dict,
            )
            self.decisions.append(dec)
            return dec

        trigger = self._trigger_reason(signals)
        if not trigger:
            dec = EscalationDecision(
                step=step,
                from_tier=from_tier,
                to_tier=from_tier,
                from_profile=from_profile,
                to_profile=from_profile,
                escalated=False,
                reason="no_visible_failure",
                estimated_cost_cny=0.0,
                remaining_budget_cny=signals.remaining_budget_cny,
                signals=sig_dict,
            )
            self.decisions.append(dec)
            return dec

        if self._escalations_done >= self.policy.max_escalations:
            dec = EscalationDecision(
                step=step,
                from_tier=from_tier,
                to_tier=from_tier,
                from_profile=from_profile,
                to_profile=from_profile,
                escalated=False,
                reason="max_escalations_reached",
                estimated_cost_cny=0.0,
                remaining_budget_cny=signals.remaining_budget_cny,
                signals=sig_dict,
            )
            self.decisions.append(dec)
            return dec

        candidate = next_tier(from_tier, max_tier=self.policy.max_tier)
        if candidate is None:
            dec = EscalationDecision(
                step=step,
                from_tier=from_tier,
                to_tier=from_tier,
                from_profile=from_profile,
                to_profile=from_profile,
                escalated=False,
                reason="already_at_max_tier",
                estimated_cost_cny=0.0,
                remaining_budget_cny=signals.remaining_budget_cny,
                signals=sig_dict,
            )
            self.decisions.append(dec)
            return dec

        target_profile = self._raw_target_profile(candidate)
        # S1-T1 强校验：升档目标若为非本地档案，先验证数据外发权限
        if not is_local_profile(target_profile, settings=self.settings):
            try:
                ensure_profile_allowed(target_profile, settings=self.settings)
            except PrivacyViolationError:
                dec = EscalationDecision(
                    step=step,
                    from_tier=from_tier,
                    to_tier=from_tier,
                    from_profile=from_profile,
                    to_profile=from_profile,
                    escalated=False,
                    reason=f"outbound_denied_by_privacy_boundary:{target_profile}",
                    estimated_cost_cny=0.0,
                    remaining_budget_cny=signals.remaining_budget_cny,
                    signals=sig_dict,
                )
                self.decisions.append(dec)
                return dec

        est_cost = max(0.0, float(signals.estimated_next_cost_cny or 0.0))
        if signals.remaining_budget_cny is not None and signals.remaining_budget_cny < est_cost:
            dec = EscalationDecision(
                step=step,
                from_tier=from_tier,
                to_tier=from_tier,
                from_profile=from_profile,
                to_profile=from_profile,
                escalated=False,
                reason="budget_insufficient",
                estimated_cost_cny=round(est_cost, 6),
                remaining_budget_cny=round(float(signals.remaining_budget_cny), 6),
                signals=sig_dict,
            )
            self.decisions.append(dec)
            return dec

        # 全部校验通过：执行升档
        self.current_tier = candidate
        self._escalations_done += 1
        next_remaining = (
            None
            if signals.remaining_budget_cny is None
            else round(float(signals.remaining_budget_cny) - est_cost, 6)
        )
        dec = EscalationDecision(
            step=step,
            from_tier=from_tier,
            to_tier=candidate,
            from_profile=from_profile,
            to_profile=target_profile,
            escalated=True,
            reason=trigger,
            estimated_cost_cny=round(est_cost, 6),
            remaining_budget_cny=next_remaining,
            signals=sig_dict,
        )
        self.decisions.append(dec)
        return dec

    def trajectory(self) -> list[dict[str, Any]]:
        """返回完整升档轨迹列表（便于回放不变性断言与审计落盘）。"""
        return [d.to_dict() for d in self.decisions]

    def summary(self) -> dict[str, Any]:
        """汇总本次运行的自动升档次数、最终档位、预估升档成本与全部决策理由。"""
        esc = [d for d in self.decisions if d.escalated]
        return {
            "enabled": self.enabled,
            "final_tier": self.current_tier,
            "escalation_count": len(esc),
            "estimated_escalation_cost_cny": round(sum(d.estimated_cost_cny for d in esc), 6),
            "reasons": [d.reason for d in self.decisions],
            "initial_verdict": (
                {
                    "tier": self.initial_verdict.tier,
                    "score": self.initial_verdict.score,
                    "reasons": list(self.initial_verdict.reasons),
                    "source": self.initial_verdict.source,
                }
                if self.initial_verdict is not None
                else None
            ),
        }


__all__ = [
    "AutoEscalationController",
    "AutoEscalationPolicy",
    "EscalationDecision",
    "VisibleEscalationSignals",
    "next_tier",
]
