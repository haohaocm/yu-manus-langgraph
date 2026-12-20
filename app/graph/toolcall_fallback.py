"""
漏成正文的 tool call 兜底。

vLLM 的 hermes 解析器遇到不合法的 JSON 时，会把 ``<tool_call>{...}</tool_call>`` 原样留在
``content`` 里、``tool_calls`` 为空，图会误判为「模型已给出最终答复」。这里负责：

- 从正文抽出 ``<tool_call>`` 块，宽容解析成 LangChain 结构化 tool_calls；
- 解析失败时生成回喂给模型的重试提示。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

TOOL_CALL_OPEN = "<tool_call>"

# 闭合标签缺失（输出被截断）时匹配到正文末尾
_BLOCK_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.S)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")
# JSON 里不合法的反斜杠转义（如 \( \s），补成 \\ 让它按字面量解析
_INVALID_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')


@dataclass
class LeakedParseResult:
    """一次抽取的结果：``tool_calls`` 为解析成功的调用；``errors`` 为失败原因（任一失败即整体视为失败）。"""

    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    thought: str = ""

    @property
    def ok(self) -> bool:
        """全部块都解析成功且至少有一个调用。"""
        return bool(self.tool_calls) and not self.errors


def has_leaked_tool_call(content: str) -> bool:
    """正文里是否出现了 ``<tool_call>`` 标记。"""
    return TOOL_CALL_OPEN in (content or "")


def _loads_lenient(raw: str) -> Any:
    """先严格解析；失败后允许字符串内控制字符、修补非法转义再试。仍失败抛最后一次的错误。"""
    text = _FENCE_RE.sub("", raw.strip())
    last: json.JSONDecodeError | None = None
    for candidate in (text, _INVALID_ESCAPE_RE.sub(r"\\\\", text)):
        for strict in (True, False):
            try:
                return json.loads(candidate, strict=strict)
            except json.JSONDecodeError as exc:
                last = exc
    assert last is not None
    raise last


def _parse_block(raw: str, allowed: set[str]) -> dict[str, Any]:
    """把单个 ``<tool_call>`` 块解析成 tool_call 字典；不合法抛 ValueError（文案会回喂模型）。"""
    if not raw.strip():
        raise ValueError("empty <tool_call> block")
    try:
        obj = _loads_lenient(raw)
    except json.JSONDecodeError as exc:
        snippet = raw[max(0, exc.pos - 40): exc.pos + 40].replace("\n", "\\n")
        raise ValueError(f"invalid JSON ({exc.msg} at char {exc.pos}, near: {snippet!r})") from exc
    if not isinstance(obj, dict):
        raise ValueError("tool call JSON must be an object with name and arguments")
    name = str(obj.get("name") or "").strip()
    if not name:
        raise ValueError("tool call missing 'name'")
    if allowed and name not in allowed:
        raise ValueError(f"unknown or not allowed tool {name!r}")
    args = obj.get("arguments", obj.get("args", obj.get("parameters", {})))
    if isinstance(args, str):
        try:
            args = _loads_lenient(args) if args.strip() else {}
        except json.JSONDecodeError as exc:
            raise ValueError(f"'arguments' string is not valid JSON ({exc.msg})") from exc
    if not isinstance(args, dict):
        raise ValueError("'arguments' must be a JSON object")
    return {
        "name": name,
        "args": args,
        "id": f"call_fallback_{uuid.uuid4().hex[:12]}",
        "type": "tool_call",
    }


def parse_leaked_tool_calls(content: str, allowed: set[str]) -> LeakedParseResult:
    """
    从 AI 正文抽出全部 ``<tool_call>`` 块并解析。

    ``allowed`` 为本轮已绑定的工具名（空集合表示不校验）；``thought`` 为去掉标签块后的剩余正文。
    """
    result = LeakedParseResult()
    text = content or ""
    for idx, m in enumerate(_BLOCK_RE.finditer(text), start=1):
        closed = text[m.end() - len("</tool_call>"): m.end()] == "</tool_call>"
        try:
            result.tool_calls.append(_parse_block(m.group(1), allowed))
        except ValueError as exc:
            hint = "" if closed else " (block not closed — output may be truncated)"
            result.errors.append(f"block {idx}: {exc}{hint}")
    result.thought = _BLOCK_RE.sub("", text).strip()
    return result


def build_retry_prompt(errors: list[str]) -> str:
    """解析失败时回喂给模型的提示：说明没有任何工具被执行、错在哪、怎么重发。"""
    detail = "; ".join(errors) or "unknown parse error"
    return (
        "[toolcall_retry] Your previous reply contained a <tool_call> block that could not be "
        f"parsed, so NO tool was executed. Error: {detail}. "
        "Re-issue the tool call as a proper function call with valid JSON arguments. "
        "In JSON strings write a newline as a single \\n and a double quote as \\\" "
        "(never \\\\n). For code with many quotes or lines, use several small `str_replace` "
        "edits instead of one large `write_file`."
    )
