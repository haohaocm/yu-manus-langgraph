"""Explore 探索报告结构（E0 骨架；E1 由小 Agent 填满）。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ExploreReport:
    """
    大规模探索交回主 Agent 的结构化摘要。

    - summary：给人/主模型读的结论
    - paths：相关文件路径列表
    - uncertainties：仍不确定、建议主 Agent 再确认的点
    - notes：可选调试短记（勿塞长检索原文）
    """

    summary: str = ""
    paths: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict:
        """序列化，便于 state / SSE / 测试。"""
        return {
            "summary": self.summary,
            "paths": list(self.paths),
            "uncertainties": list(self.uncertainties),
            "notes": self.notes,
        }

    @classmethod
    def empty(cls, *, notes: str = "") -> ExploreReport:
        """构造空报告占位。"""
        return cls(summary="", paths=[], uncertainties=[], notes=notes)
