"""表面历史过滤：从完整 messages 派生「工作近窗」可见段（不删 checkpoint）。"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import BaseMessage, HumanMessage


def message_run_id(msg: BaseMessage) -> str:
    """读取消息上的 run_id（Human 打在 additional_kwargs；无则空串）。"""
    kwargs = getattr(msg, "additional_kwargs", None) or {}
    if not isinstance(kwargs, dict):
        return ""
    return str(kwargs.get("run_id") or "").strip()


def filter_surface_messages(
    messages: Sequence[BaseMessage] | None,
    suppressed_run_ids: Sequence[str] | None = None,
    *,
    committed_run_ids: Sequence[str] | None = None,
    current_run_id: str = "",
) -> list[BaseMessage]:
    """
    按会话提交契约切出表面历史。

    - 始终隐藏 ``suppressed`` 段（取消轮）。
    - 若传入 ``committed_run_ids``（含空列表）：只保留
      **已提交 run** ∪ **当前 run 短期** ∪ **无 run_id 的旧消息**；
      ``committed_run_ids is None`` 时不做提交过滤（兼容旧 checkpoint）。
    - 规则：从被藏 Human 起隐藏，直到下一条可见 Human。
    """
    msgs = list(messages or [])
    if not msgs:
        return msgs

    suppressed = {str(x).strip() for x in (suppressed_run_ids or []) if str(x).strip()}
    commit_mode = committed_run_ids is not None
    committed = {str(x).strip() for x in (committed_run_ids or []) if str(x).strip()}
    current = (current_run_id or "").strip()

    if not suppressed and not commit_mode:
        return msgs

    def _human_hidden(rid: str) -> bool:
        """判断该 Human 所属 attempt 是否应从表面隐藏。"""
        if rid and rid in suppressed:
            return True
        if commit_mode and rid and rid not in committed and rid != current:
            return True
        return False

    out: list[BaseMessage] = []
    hiding = False
    for msg in msgs:
        if isinstance(msg, HumanMessage):
            rid = message_run_id(msg)
            if _human_hidden(rid):
                hiding = True
                continue
            hiding = False
            out.append(msg)
            continue
        if hiding:
            continue
        out.append(msg)
    return out
