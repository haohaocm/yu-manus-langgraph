"""PLAN-CLF：一次分类结论的数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

PlanNeedConfidence = Literal["high", "low"]


@dataclass(frozen=True)
class PlanNeedVerdict:
    """
    是否需要显式规划的判定结果。

    - need_plan：路由用布尔（True→plan 节点）
    - confidence：high=规则可单独定案；low=建议交给 LLM（hybrid）
    - reason：短说明（日志 / SSE）
    - signals：命中的规则标签，便于调试
    - source：本阶段固定 rules；后续 llm/hybrid 会改
    """

    need_plan: bool
    confidence: PlanNeedConfidence
    reason: str
    signals: tuple[str, ...] = field(default_factory=tuple)
    source: str = "rules"

    def to_dict(self) -> dict:
        """序列化，便于日志与测试。"""
        return {
            "need_plan": self.need_plan,
            "confidence": self.confidence,
            "reason": self.reason,
            "signals": list(self.signals),
            "source": self.source,
        }
