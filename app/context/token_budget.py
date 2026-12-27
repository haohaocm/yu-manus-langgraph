"""TOK-1：进模 token 估算与硬上限裁剪（只动本轮副本，不改 checkpoint）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import ceil
from typing import Any, Sequence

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

# 旧 AIMessage 的 tool_calls 参数中，超过该长度的字符串值会被替换为占位
_ARG_TRIM_MIN_CHARS = 200

# 工具定义被聊天模板（hermes）包进 system 时附带的固定说明文字，约略估计
_TOOLS_TEMPLATE_OVERHEAD_TOKENS = 200

# 自动推导出的消息预算下限：窗口过小时也至少留这么多给消息
_MIN_AUTO_BUDGET = 512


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
                btype = str(block.get("type") or "").lower()
                if btype in ("image_url", "image", "input_image"):
                    # S2-T5：禁止把 data:image/...;base64,... 当文本展开进估算或日志
                    parts.append("[image]")
                else:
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


def tool_calls_text(msg: BaseMessage) -> str:
    """
    把 AIMessage 的 ``tool_calls``（name + args）序列化成 JSON 文本，供估算。

    这部分会随请求发给模型（如 ``write_file`` 的整段 content），不能漏算；
    非 AIMessage 或无调用时返回空串。``ensure_ascii=False`` 避免中文被转义放大。
    """
    if not isinstance(msg, AIMessage) or not msg.tool_calls:
        return ""
    payload = [
        {"name": tc.get("name"), "arguments": tc.get("args") or {}}
        for tc in msg.tool_calls
    ]
    return json.dumps(payload, ensure_ascii=False)


def estimate_messages_tokens(
    messages: Sequence[BaseMessage] | None,
    *,
    chars_per_token: float = 4.0,
) -> int:
    """对消息列表估算 token 并求和：各条 ``content`` + AIMessage 的 ``tool_calls`` 参数。"""
    total = 0
    for msg in messages or []:
        total += estimate_tokens(
            message_content_text(getattr(msg, "content", None)),
            chars_per_token=chars_per_token,
        )
        total += estimate_tokens(tool_calls_text(msg), chars_per_token=chars_per_token)
    return total


def estimate_tools_tokens(
    tools: Sequence[Any] | None,
    *,
    chars_per_token: float = 4.0,
) -> int:
    """
    估算 ``bind_tools`` 注入的工具定义（tool schema）占用的 token。

    按 OpenAI tool JSON 计字符，再加聊天模板的固定说明开销；无工具返回 0。
    单个工具无法转换时跳过，不影响整体估算。
    """
    if not tools:
        return 0
    from langchain_core.utils.function_calling import convert_to_openai_tool

    chars = 0
    for tool in tools:
        try:
            spec = convert_to_openai_tool(tool)
        except Exception:  # noqa: BLE001 — 非标准工具对象只影响估算
            continue
        chars += len(json.dumps(spec, ensure_ascii=False))
    if chars_per_token <= 0:
        raise ValueError("chars_per_token must be > 0")
    return int(ceil(chars / float(chars_per_token))) + _TOOLS_TEMPLATE_OVERHEAD_TOKENS


def effective_context_budget(
    *,
    context_window: int,
    max_output_tokens: int,
    safety_margin: int,
    tools_tokens: int = 0,
    explicit_budget: int = 0,
) -> int:
    """
    推导本次请求「消息部分」可用的 token 预算。

    - ``context_window <= 0``：不自动推导，直接返回 ``explicit_budget``（0=关闭裁剪）。
    - 否则 ``auto = 窗口 − 输出预留 − 安全余量 − 工具定义``，下限 ``_MIN_AUTO_BUDGET``；
      若 ``explicit_budget > 0`` 取两者较小值。
    """
    if context_window <= 0:
        return int(explicit_budget)
    auto = (
        int(context_window)
        - max(0, int(max_output_tokens))
        - max(0, int(safety_margin))
        - max(0, int(tools_tokens))
    )
    auto = max(_MIN_AUTO_BUDGET, auto)
    if explicit_budget > 0:
        return min(int(explicit_budget), auto)
    return auto


def output_reserve_tokens(*, min_output_tokens: int, max_output_tokens: int = 0) -> int:
    """
    CTX-8K-DYN：从窗口里为输出预留的 token 数（只保下限，不再固定预留整段输出上限）。

    - 默认取 ``min_output_tokens``（如 1024）；
    - 档案配了输出上限 ``max_output_tokens > 0`` 且比下限还小时，以上限封顶（输出不可能超过上限，多留无用）。
    """
    floor = max(0, int(min_output_tokens))
    cap = int(max_output_tokens)
    return min(floor, cap) if cap > 0 else floor


def dynamic_context_budget(
    *,
    context_window: int,
    min_output_tokens: int,
    safety_margin: int,
    max_output_tokens: int = 0,
    tools_tokens: int = 0,
    explicit_budget: int = 0,
) -> int:
    """
    CTX-8K-DYN：按「本步实际所用模型」的窗口推导消息预算。

    预算 = 窗口 − 工具定义 − 安全余量 − 输出下限（见 :func:`output_reserve_tokens`），
    再与显式预算（云端成本帽）取较小值；窗口 ≤ 0 时退回显式预算（0=不裁）。
    与 :func:`effective_context_budget` 的区别只在输出预留：固定上限 → 动态下限。
    """
    reserve = output_reserve_tokens(
        min_output_tokens=min_output_tokens, max_output_tokens=max_output_tokens
    )
    return effective_context_budget(
        context_window=context_window,
        max_output_tokens=reserve,
        safety_margin=safety_margin,
        tools_tokens=tools_tokens,
        explicit_budget=explicit_budget,
    )


def dynamic_output_tokens(
    *,
    context_window: int,
    est_input_tokens: int,
    safety_margin: int,
) -> int:
    """
    CTX-8K-DYN：估算本步还能留给输出的 token 数 = 窗口 − 估算输入（含工具定义）− 安全余量。

    窗口 ≤ 0（未知）返回 0；结果不小于 0。只用于观测与后续按需设置 ``max_tokens``。
    """
    if context_window <= 0:
        return 0
    return max(
        0, int(context_window) - max(0, int(est_input_tokens)) - max(0, int(safety_margin))
    )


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


def _trim_tool_call_args(msg: AIMessage) -> AIMessage | None:
    """
    把 AIMessage 中过长的 tool_calls 字符串参数换成 ``[trimmed N chars]``。

    保留工具名、id 与短参数（如 path），使「调用 → ToolMessage」配对不断；
    无可裁参数时返回 ``None``。
    """
    if not msg.tool_calls:
        return None
    changed = False
    new_calls: list[dict[str, Any]] = []
    for tc in msg.tool_calls:
        args = dict(tc.get("args") or {})
        for key, val in list(args.items()):
            if isinstance(val, str) and len(val) > _ARG_TRIM_MIN_CHARS:
                args[key] = f"[trimmed {len(val)} chars]"
                changed = True
        new_calls.append({**tc, "args": args})
    if not changed:
        return None
    return AIMessage(
        content=msg.content,
        tool_calls=new_calls,
        id=getattr(msg, "id", None),
    )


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

    # 阶段 1b：从早到晚压缩旧 AIMessage 里过长的 tool_calls 参数（写文件的整段代码等）
    for i, msg in enumerate(out):
        if i in protected or not isinstance(msg, AIMessage):
            continue
        slim = _trim_tool_call_args(msg)
        if slim is None:
            continue
        out[i] = slim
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
    "dynamic_context_budget",
    "dynamic_output_tokens",
    "effective_context_budget",
    "output_reserve_tokens",
    "estimate_messages_tokens",
    "estimate_tokens",
    "estimate_tools_tokens",
    "message_content_text",
    "tool_calls_text",
    "trim_messages_to_budget",
]
