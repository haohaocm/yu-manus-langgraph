"""REASON-TASK T0：任务类型枚举与分类结论。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class TaskType(str, Enum):
    """
    任务类型（与 plan_clf 的 need_plan 正交）。

    - qa：问答 / 解释 / 寒暄
    - edit：改码 / 写文件 / 落地实现
    - explore：调研目录、检索用法、只读摸底
    - general：无强信号时的兜底
    """

    QA = "qa"
    EDIT = "edit"
    EXPLORE = "explore"
    GENERAL = "general"


_VALID = {m.value for m in TaskType}


def normalize_task_type(value: str | TaskType | None) -> TaskType:
    """把字符串或枚举收成合法 TaskType；非法则 general。"""
    if isinstance(value, TaskType):
        return value
    raw = str(value or "").strip().lower()
    if raw in _VALID:
        return TaskType(raw)
    return TaskType.GENERAL


@dataclass(frozen=True)
class TaskTypeVerdict:
    """
    一次任务类型判定：类型 + 短原因 + 来源 + 命中信号 + 置信度。

    ``confidence``：``high`` 表示可直接定案；``low`` 表示规则拿不准，混合模式下交给小模型复判。
    """

    task_type: TaskType
    reason: str
    source: str = "rules"
    signals: tuple[str, ...] = field(default_factory=tuple)
    confidence: str = "high"

    def to_dict(self) -> dict:
        """序列化，便于日志与测试。"""
        return {
            "task_type": self.task_type.value,
            "reason": self.reason,
            "source": self.source,
            "signals": list(self.signals),
            "confidence": self.confidence,
        }
