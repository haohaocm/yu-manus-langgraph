"""短期记忆门面：本轮 run 的 scratch（重置 / 视图 / 关闭）。"""

from __future__ import annotations

from typing import Any, Mapping


class ShortTermMemory:
    """
    当前 ``run_id`` 下的短期工作区视图。

    不负责会话晋升或磁盘落盘；开跑重置经 ``for_new_run``。
    """

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        """用短期字段字典构造视图；缺省为空运行态。"""
        self._data: dict[str, Any] = dict(data or {})
        self._closed: bool = False

    @classmethod
    def for_new_run(cls, run_id: str = "") -> dict[str, Any]:
        """
        构造本轮短期初值 patch（开跑或续聊换 run）。

        委托字段表，保持与 MEM-LAYERS M1 一致。
        """
        from app.context.memory_layers import short_term_reset_values

        return short_term_reset_values(run_id=run_id)

    @classmethod
    def from_state(cls, state: Mapping[str, Any] | None) -> ShortTermMemory:
        """从图谱 state 抽取短期字段，得到只读视图对象。"""
        from app.context.memory_layers import SHORT_TERM_KEYS

        src = state or {}
        data = {k: src[k] for k in SHORT_TERM_KEYS if k in src}
        return cls(data)

    @property
    def run_id(self) -> str:
        """本轮运行身份。"""
        return str(self._data.get("run_id") or "").strip()

    @property
    def step_logs(self) -> list[str]:
        """本轮步骤日志副本。"""
        return list(self._data.get("step_logs") or [])

    @property
    def closed(self) -> bool:
        """是否已语义关闭本轮短期。"""
        return self._closed

    def as_state_patch(self) -> dict[str, Any]:
        """返回可写回图 state 的短期字段副本。"""
        return dict(self._data)

    def close(self) -> None:
        """语义关闭本轮短期；不负责 Session.promote。"""
        self._closed = True
