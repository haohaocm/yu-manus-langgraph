"""发给模型的历史投影：近窗 +（可选）滚动摘要与可回查线索。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage

from app.context.pointers import Pointer, build_pointers, format_pointers_block
from app.context.summary import (
    SummaryAdvanceResult,
    advance_rolling_summary,
    visible_summary_text,
)
from app.context.surface import filter_surface_messages
from app.context.window import (
    flatten_turns,
    peel_first_user,
    segment_turns,
    split_recent_older,
)


@dataclass(frozen=True)
class ModelContextBuild:
    """一次完备投影的结果：进模型的历史消息 + 需写回 state 的摘要字段。"""

    messages: tuple[BaseMessage, ...]
    rolling_summary: str
    summary_through_turn: int
    summary_pending_rules: str
    summary_pending_turn_count: int
    pointers: tuple[Pointer, ...]


def project_messages(
    messages: list[BaseMessage],
    *,
    max_turns: int = 5,
    suppressed_run_ids: list[str] | None = None,
    committed_run_ids: list[str] | None = None,
    current_run_id: str = "",
) -> list[BaseMessage]:
    """
    最小投影：保留首条用户问题 + 最近 ``max_turns`` 个模型回合原文。

    不含摘要/线索；完备投影请用 ``build_model_context``。
    """
    built = build_model_context(
        messages,
        max_turns=max_turns,
        summary_enabled=False,
        suppressed_run_ids=suppressed_run_ids,
        committed_run_ids=committed_run_ids,
        current_run_id=current_run_id,
    )
    return list(built.messages)


def build_model_context(
    messages: list[BaseMessage],
    *,
    max_turns: int = 5,
    summary_enabled: bool = True,
    summary_mode: str = "hybrid",
    pointer_max: int = 20,
    llm_batch_size: int = 5,
    rolling_summary: str = "",
    summary_through_turn: int = -1,
    summary_pending_rules: str = "",
    summary_pending_turn_count: int = 0,
    llm: BaseChatModel | Any | None = None,
    suppressed_run_ids: list[str] | None = None,
    committed_run_ids: list[str] | None = None,
    current_run_id: str = "",
) -> ModelContextBuild:
    """
    组装本轮喂给模型的历史窗口（不含 System / NEXT_STEP）。

    顺序：可选「摘要+pointers」上下文消息 → 首条用户问题 → 近窗原文。
    若开启摘要，会对 ``older`` 做增量滚动摘要（规则立即可见，LLM 按批压缩）。
    MEM-LAYERS：先按 suppress +（可选）committed∪当前 run 过滤，再切近窗。
    """
    messages = filter_surface_messages(
        messages,
        suppressed_run_ids,
        committed_run_ids=committed_run_ids,
        current_run_id=current_run_id,
    )
    if not messages:
        return ModelContextBuild(
            messages=(),
            rolling_summary=rolling_summary or "",
            summary_through_turn=int(summary_through_turn),
            summary_pending_rules=summary_pending_rules or "",
            summary_pending_turn_count=int(summary_pending_turn_count),
            pointers=(),
        )

    first_user, rest = peel_first_user(messages)
    turns = segment_turns(rest)

    if not turns:
        out: list[BaseMessage] = []
        if first_user is not None:
            out.append(first_user)
        out.extend(rest)
        return ModelContextBuild(
            messages=tuple(out),
            rolling_summary=rolling_summary or "",
            summary_through_turn=int(summary_through_turn),
            summary_pending_rules=summary_pending_rules or "",
            summary_pending_turn_count=int(summary_pending_turn_count),
            pointers=(),
        )

    recent, older = split_recent_older(turns, max_turns)

    adv = SummaryAdvanceResult(
        rolling_summary=rolling_summary or "",
        summarized_through=int(summary_through_turn),
        pending_rules=summary_pending_rules or "",
        pending_turn_count=int(summary_pending_turn_count),
    )
    pointers: list[Pointer] = []

    if summary_enabled and older:
        adv = advance_rolling_summary(
            adv.rolling_summary,
            older,
            summarized_through=adv.summarized_through,
            mode=summary_mode,
            llm=llm if summary_mode in ("hybrid", "llm") else None,
            pending_rules=adv.pending_rules,
            pending_turn_count=adv.pending_turn_count,
            llm_batch_size=llm_batch_size,
        )
        pointers = build_pointers(older, max_pointers=pointer_max)

    out_msgs: list[BaseMessage] = []
    ctx_block = _format_projection_side_context(
        rolling_summary=adv.rolling_summary,
        pending_rules=adv.pending_rules,
        pointers=pointers,
        summary_enabled=summary_enabled,
    )
    if ctx_block:
        out_msgs.append(HumanMessage(content=ctx_block))

    if first_user is not None:
        out_msgs.append(first_user)
    out_msgs.extend(flatten_turns(recent))

    return ModelContextBuild(
        messages=tuple(out_msgs),
        rolling_summary=adv.rolling_summary,
        summary_through_turn=adv.summarized_through,
        summary_pending_rules=adv.pending_rules,
        summary_pending_turn_count=adv.pending_turn_count,
        pointers=tuple(pointers),
    )


def _format_projection_side_context(
    *,
    rolling_summary: str,
    pending_rules: str,
    pointers: list[Pointer],
    summary_enabled: bool,
) -> str:
    """把摘要可见文本与 pointers 合成一条旁注消息正文。"""
    if not summary_enabled:
        return ""
    parts: list[str] = []
    summary_text = visible_summary_text(rolling_summary, pending_rules)
    if summary_text:
        parts.append(summary_text)
    ptr_block = format_pointers_block(pointers)
    if ptr_block:
        parts.append(ptr_block)
    if not parts:
        return ""
    return (
        "[context_projection]\n"
        + "\n\n".join(parts)
        + "\n\n(Use read_file on listed paths when you need details; do not invent.)"
    )
