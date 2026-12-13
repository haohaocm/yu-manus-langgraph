"""TOK-1：进模 token 估算与硬上限裁剪（只动本轮副本，不改 checkpoint）。"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

# Tool 被裁掉正文时的占位（仍保留 tool_call_id，避免对话结构坏掉）
_TOOL_TRIM_PLACEHOLDER = (
    "[trimmed: tool result omitted to fit context token budget; "
    "use read_file on persisted path if needed]"
)


def message_content_text(content: object) -> str:
    """把消息 ``content``（str 或块列表）展成纯文本，供估算。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                parts.append(text if isinstance(text, str) else str(block))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content)


def estimate_tokens(text: str, *, chars_per_token: float = 4.0) -> int:
    """
    用字符数近似 token（词元）数；不调用远端、不依赖真实 tokenizer。

    ``chars_per_token`` 须 > 0；默认 4（英文偏乐观、中文偏紧，可配置）。
    """
    if chars_per_token <= 0:
        raise ValueError("chars_per_token must be > 0")
    n = len(text or "")
    if n == 0:
        return 0
    return int(ceil(n / float(chars_per_token)))


def estimate_messages_tokens(
    messages: Sequence[BaseMessage] | None,
    *,
    chars_per_token: float = 4.0,
) -> int:
    """对消息列表各条 ``content`` 估算 token 并求和（忽略 tool_calls 等结构化字段）。"""
    total = 0
    for msg in messages or []:
        total += estimate_tokens(
            message_content_text(getattr(msg, "content", None)),
            chars_per_token=chars_per_token,
        )
    return total


@dataclass(frozen=True)
class TrimResult:
    """一次进模裁剪的结果。"""

    messages: tuple[BaseMessage, ...]
    trimmed: bool
    tokens_before: int
    tokens_after: int
    budget: int


def _copy_with_content(msg: BaseMessage, content: str) -> BaseMessage:
    """复制消息并替换正文（保持类型与关键 id）。"""
    if isinstance(msg, ToolMessage):
        return ToolMessage(
            content=content,
            tool_call_id=msg.tool_call_id,
            name=getattr(msg, "name", None),
            id=getattr(msg, "id", None),
        )
    if isinstance(msg, AIMessage):
        return AIMessage(
            content=content,
            tool_calls=list(msg.tool_calls or []),
            id=getattr(msg, "id", None),
        )
    if isinstance(msg, SystemMessage):
        return SystemMessage(content=content, id=getattr(msg, "id", None))
    if isinstance(msg, HumanMessage):
        return HumanMessage(content=content, id=getattr(msg, "id", None))
    # 未知类型：尽量用同型构造
    return msg.__class__(content=content)  # type: ignore[call-arg]


def _protected_indices(messages: list[BaseMessage]) -> set[int]:
    """
    必留下标：首条 System、末条 Human（NEXT_STEP）、第一条用户 Human。
    """
    protected: set[int] = set()
    if not messages:
        return protected
    if isinstance(messages[0], SystemMessage):
        protected.add(0)
    if isinstance(messages[-1], HumanMessage):
        protected.add(len(messages) - 1)
    for i, msg in enumerate(messages):
        if isinstance(msg, HumanMessage) and i not in protected:
            protected.add(i)
            break
    return protected


def trim_messages_to_budget(
    messages: Sequence[BaseMessage] | None,
    budget: int,
    *,
    chars_per_token: float = 4.0,
) -> TrimResult:
    """
    将进模消息裁到估算 token ≤ ``budget``。

    - ``budget <= 0``：关闭裁剪，原样返回。
    - 只返回新列表副本；不修改入参对象（替换正文时新建消息）。
    - 优先压缩非保护位的 ToolMessage，再压缩其它非保护消息。
    """
    src = list(messages or [])
    before = estimate_messages_tokens(src, chars_per_token=chars_per_token)
    if budget <= 0:
        return TrimResult(
            messages=tuple(src),
            trimmed=False,
            tokens_before=before,
            tokens_after=before,
            budget=int(budget),
        )
    if before <= budget:
        return TrimResult(
            messages=tuple(src),
            trimmed=False,
            tokens_before=before,
            tokens_after=before,
            budget=int(budget),
        )

    out = list(src)
    protected = _protected_indices(out)
    changed = False

    def _fit() -> bool:
        return estimate_messages_tokens(out, chars_per_token=chars_per_token) <= budget

    # 阶段 1：从早到晚压缩 ToolMessage
    for i, msg in enumerate(out):
        if i in protected or not isinstance(msg, ToolMessage):
            continue
        text = message_content_text(msg.content)
        if text == _TOOL_TRIM_PLACEHOLDER or estimate_tokens(
            text, chars_per_token=chars_per_token
        ) <= estimate_tokens(_TOOL_TRIM_PLACEHOLDER, chars_per_token=chars_per_token):
            continue
        out[i] = _copy_with_content(msg, _TOOL_TRIM_PLACEHOLDER)
        changed = True
        if _fit():
            after = estimate_messages_tokens(out, chars_per_token=chars_per_token)
            return TrimResult(
                messages=tuple(out),
                trimmed=True,
                tokens_before=before,
                tokens_after=after,
                budget=int(budget),
            )

    # 阶段 2：压缩其它非保护消息（摘要侧车、旧 AI 等）
    for i, msg in enumerate(out):
        if i in protected:
            continue
        if isinstance(msg, ToolMessage):
            continue  # 已处理
        stub = "[trimmed]"
        if message_content_text(msg.content) == stub:
            continue
        out[i] = _copy_with_content(msg, stub)
        changed = True
        if _fit():
            after = estimate_messages_tokens(out, chars_per_token=chars_per_token)
            return TrimResult(
                messages=tuple(out),
                trimmed=True,
                tokens_before=before,
                tokens_after=after,
                budget=int(budget),
            )

    # 阶段 3：仍超限则缩短「首条用户」Human（保留末条 NEXT_STEP 与 System）
    for i, msg in enumerate(out):
        if i == 0 and isinstance(msg, SystemMessage):
            continue
        if i == len(out) - 1:
            continue
        if not isinstance(msg, HumanMessage):
            continue
        raw = message_content_text(msg.content)
        if len(raw) <= 200:
            break
        out[i] = _copy_with_content(msg, raw[:200] + "…[trimmed]")
        changed = True
        break

    # 阶段 4：仍超限则缩短末条 Human（总结单包 / 超长 NEXT_STEP）；尽量不碰 System
    if not _fit() and out and isinstance(out[-1], HumanMessage):
        sys_tokens = 0
        if isinstance(out[0], SystemMessage):
            sys_tokens = estimate_tokens(
                message_content_text(out[0].content),
                chars_per_token=chars_per_token,
            )
        allow_tokens = max(32, int(budget) - sys_tokens - 8)
        allow_chars = max(64, int(allow_tokens * float(chars_per_token)))
        raw = message_content_text(out[-1].content)
        if len(raw) > allow_chars:
            out[-1] = _copy_with_content(out[-1], raw[:allow_chars] + "…[trimmed]")
            changed = True

    after = estimate_messages_tokens(out, chars_per_token=chars_per_token)
    return TrimResult(
        messages=tuple(out),
        trimmed=changed or after < before,
        tokens_before=before,
        tokens_after=after,
        budget=int(budget),
    )


__all__ = [
    "TrimResult",
    "estimate_messages_tokens",
    "estimate_tokens",
    "message_content_text",
    "trim_messages_to_budget",
]
