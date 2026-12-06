"""QUERY-REWRITE：一次提问整理的结果结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RewriteConfidence = Literal["high", "low"]
RewriteSource = Literal["skip", "rules", "llm", "disabled"]


@dataclass(frozen=True)
class RewriteResult:
    """
    提问整理结果。

    - rewritten_text：给下游（plan_clf / plan / reason）读的有效任务文本
    - need_clarify：是否仍缺关键信息（MVP 只标记，不 interrupt）
    - clarify_question：建议向用户补问的一句（可空）
    - confidence：high=规则可定案；low=曾需或不稳
    - source：skip（短句跳过）/ rules / llm
    - reason：短说明（日志 / SSE）
    - signals：调试标签
    """

    rewritten_text: str
    need_clarify: bool = False
    clarify_question: str | None = None
    confidence: RewriteConfidence = "high"
    source: RewriteSource = "skip"
    reason: str = ""
    signals: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        """序列化，便于日志与测试。"""
        return {
            "rewritten_text": self.rewritten_text,
            "need_clarify": self.need_clarify,
            "clarify_question": self.clarify_question,
            "confidence": self.confidence,
            "source": self.source,
            "reason": self.reason,
            "signals": list(self.signals),
        }
