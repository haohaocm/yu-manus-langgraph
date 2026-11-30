"""滚动摘要：规则抽取事实；可选攒批后再用 LLM 压缩。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from app.context.pointers import (
    _extract_persisted_path,
    _tool_names_from_ai,
    _write_paths_from_ai,
)
from app.context.window import Turn

_SUMMARY_HEADER = "## Rolling summary"
_PENDING_HEADER = "## Pending facts (not LLM-compacted yet)"

SummaryMode = Literal["rules", "llm", "hybrid"]

_LLM_COMPACT_SYSTEM = """你是 Agent 会话压缩器。输入是「已用规则抽出的事实骨架」（工具名、路径、结果预览）。
任务：改写成更短的中文要点，便于后续模型续跑。
硬性约束：
1. 禁止编造未出现的文件、结论、数字。
2. 必须保留所有 path= / write_target 路径原文。
3. 保留工具名与关键成功/失败信息。
4. 不要输出开场白；直接输出条目（可用 - 列表）。"""


@dataclass(frozen=True)
class SummaryAdvanceResult:
    """一次增量摘要后的状态（供组装器写入图 state）。"""

    rolling_summary: str
    summarized_through: int
    pending_rules: str
    pending_turn_count: int


def select_ejected_turns(
    older_turns: list[Turn],
    *,
    summarized_through: int,
) -> list[Turn]:
    """选出尚未并入摘要的 older 回合（index 大于已吸收下标）。"""
    return [t for t in older_turns if t.index > int(summarized_through)]


def summarize_turn_rules(turn: Turn, *, preview_chars: int = 120) -> str:
    """把单个 Turn 压成多行模板（工具名、路径、结果预览）；不编造未出现内容。"""
    ai = turn.ai
    names = _tool_names_from_ai(ai)
    lines = [f"- turn={turn.index} tools=[{','.join(names) or 'none'}]"]

    thought = (ai.content or "").strip().replace("\n", " ")
    if thought:
        if len(thought) > preview_chars:
            thought = thought[: preview_chars - 1] + "…"
        lines.append(f"  think: {thought}")

    for wpath in _write_paths_from_ai(ai):
        lines.append(f"  write_target: {wpath}")

    for msg in turn.messages[1:]:
        if not isinstance(msg, ToolMessage):
            continue
        text = str(msg.content or "")
        path = _extract_persisted_path(text)
        preview = text.strip().replace("\n", " ")
        if len(preview) > preview_chars:
            preview = preview[: preview_chars - 1] + "…"
        tname = msg.name or "tool"
        if path:
            lines.append(f"  {tname}: path={path} preview={preview}")
        else:
            lines.append(f"  {tname}: {preview or '(empty)'}")

    return "\n".join(lines)


def rules_block_for_turns(
    turns: list[Turn], *, preview_chars: int = 120
) -> str:
    """把若干 Turn 打成一段规则事实块。"""
    if not turns:
        return ""
    return "\n".join(
        summarize_turn_rules(t, preview_chars=preview_chars) for t in turns
    )


def compact_facts_with_llm(
    facts_block: str,
    llm: BaseChatModel,
) -> str:
    """用 LLM 压缩规则事实块；失败或空输入时回退原文。"""
    text = (facts_block or "").strip()
    if not text:
        return ""
    try:
        ai = llm.invoke(
            [
                SystemMessage(content=_LLM_COMPACT_SYSTEM),
                HumanMessage(content="请压缩下列事实骨架：\n\n" + text),
            ]
        )
        out = (getattr(ai, "content", None) or "").strip()
        return out or text
    except Exception:
        return text


def _append_section(prev: str, header: str, body: str) -> str:
    """在滚动摘要后追加一节正文。"""
    body = (body or "").strip()
    if not body:
        return prev or ""
    prev = (prev or "").strip()
    if not prev:
        return f"{header}\n{body}"
    if not prev.startswith(_SUMMARY_HEADER):
        prev = f"{_SUMMARY_HEADER}\n{prev}"
    return f"{prev}\n{body}"


def _join_pending(prev_pending: str, addition: str) -> str:
    """合并两段待 LLM 压缩的规则事实。"""
    prev_pending = (prev_pending or "").strip()
    addition = (addition or "").strip()
    if not prev_pending:
        return addition
    if not addition:
        return prev_pending
    return f"{prev_pending}\n{addition}"


def visible_summary_text(
    rolling_summary: str,
    pending_rules: str = "",
) -> str:
    """
    拼出投影可见的摘要全文：已压缩部分 + 尚未 LLM 压缩的规则事实。

    保证近窗外内容不会出现「既不在近窗也不在摘要」的空洞。
    """
    rolled = (rolling_summary or "").strip()
    pending = (pending_rules or "").strip()
    if rolled and pending:
        return f"{rolled}\n\n{_PENDING_HEADER}\n{pending}"
    if rolled:
        return rolled if rolled.startswith(_SUMMARY_HEADER) else (
            f"{_SUMMARY_HEADER}\n{rolled}"
        )
    if pending:
        return f"{_SUMMARY_HEADER}\n{_PENDING_HEADER}\n{pending}"
    return ""


def update_rolling_summary(
    prev_summary: str,
    ejected_turns: list[Turn],
    *,
    preview_chars: int = 120,
    mode: SummaryMode = "rules",
    llm: BaseChatModel | None = None,
    pending_rules: str = "",
    pending_turn_count: int = 0,
    llm_batch_size: int = 5,
) -> SummaryAdvanceResult:
    """
    将新挤出回合并入摘要状态。

    - ``rules``：规则事实立即写入 ``rolling_summary``
    - ``hybrid`` / ``llm``：规则先进入 ``pending_rules``（可见）；
      当待压缩回合数 ≥ ``llm_batch_size`` 且提供了 llm 时，再 LLM 压缩并并入 ``rolling_summary``
    """
    through_placeholder = -1  # 由 advance 填 through；本函数不改 through
    if not ejected_turns and pending_turn_count < max(1, int(llm_batch_size)):
        return SummaryAdvanceResult(
            rolling_summary=prev_summary or "",
            summarized_through=through_placeholder,
            pending_rules=pending_rules or "",
            pending_turn_count=int(pending_turn_count),
        )

    facts = rules_block_for_turns(ejected_turns, preview_chars=preview_chars)
    normalized: SummaryMode = mode if mode in ("rules", "llm", "hybrid") else "rules"

    if normalized == "rules" or llm is None:
        # 无模型或不启用 LLM：规则直接落滚动摘要；顺带清空 pending
        merged_pending = _join_pending(pending_rules, facts)
        new_rolling = _append_section(
            prev_summary, _SUMMARY_HEADER, merged_pending
        )
        return SummaryAdvanceResult(
            rolling_summary=new_rolling,
            summarized_through=through_placeholder,
            pending_rules="",
            pending_turn_count=0,
        )

    # hybrid / llm：先挂 pending，攒批再压
    new_pending = _join_pending(pending_rules, facts)
    new_count = int(pending_turn_count) + len(ejected_turns)
    batch = max(1, int(llm_batch_size))
    rolling = prev_summary or ""

    if new_count >= batch:
        compacted = compact_facts_with_llm(new_pending, llm)
        rolling = _append_section(rolling, _SUMMARY_HEADER, compacted)
        return SummaryAdvanceResult(
            rolling_summary=rolling,
            summarized_through=through_placeholder,
            pending_rules="",
            pending_turn_count=0,
        )

    return SummaryAdvanceResult(
        rolling_summary=rolling,
        summarized_through=through_placeholder,
        pending_rules=new_pending,
        pending_turn_count=new_count,
    )


def advance_rolling_summary(
    prev_summary: str,
    older_turns: list[Turn],
    *,
    summarized_through: int = -1,
    preview_chars: int = 120,
    mode: SummaryMode | str = "rules",
    llm: Any | None = None,
    pending_rules: str = "",
    pending_turn_count: int = 0,
    llm_batch_size: int = 5,
) -> SummaryAdvanceResult:
    """
    对 older 做增量摘要，返回完整摘要状态。

    仅处理新挤出回合；近窗未满时若无 pending 积压则空操作。
    """
    normalized: SummaryMode
    if mode in ("rules", "llm", "hybrid"):
        normalized = mode  # type: ignore[assignment]
    else:
        normalized = "rules"

    ejected = select_ejected_turns(
        older_turns, summarized_through=summarized_through
    )
    if not ejected:
        return SummaryAdvanceResult(
            rolling_summary=prev_summary or "",
            summarized_through=int(summarized_through),
            pending_rules=pending_rules or "",
            pending_turn_count=int(pending_turn_count),
        )

    result = update_rolling_summary(
        prev_summary,
        ejected,
        preview_chars=preview_chars,
        mode=normalized,
        llm=llm,
        pending_rules=pending_rules,
        pending_turn_count=pending_turn_count,
        llm_batch_size=llm_batch_size,
    )
    new_through = max(int(summarized_through), max(t.index for t in ejected))
    return SummaryAdvanceResult(
        rolling_summary=result.rolling_summary,
        summarized_through=new_through,
        pending_rules=result.pending_rules,
        pending_turn_count=result.pending_turn_count,
    )


def format_summary_block(summary: str) -> str:
    """整理成可拼进投影的摘要块；空则返回空串。"""
    text = (summary or "").strip()
    if not text:
        return ""
    if not text.startswith(_SUMMARY_HEADER):
        return f"{_SUMMARY_HEADER}\n{text}"
    return text
