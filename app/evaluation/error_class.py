"""
工具结果错误分类：瞬时（可同节点重试）vs 逻辑（回 reason）。

无法可靠分类时归为 logic（宁可不自动重试）。
"""

from __future__ import annotations

import re
from typing import Literal

from app.plan.progress import tool_result_is_success

ErrorClass = Literal["ok", "transient", "logic"]

# 瞬时：超时 / 网络 / 连接 / 网关类（对工具返回文本做关键词匹配）
_TRANSIENT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"timed_out\s*=\s*true",
        r"timed?\s*out",
        r"\btimeout\b",
        r"connection\s+refused",
        r"connection\s+reset",
        r"connection\s+aborted",
        r"network\s+is\s+unreachable",
        r"temporary\s+failure",
        r"temporarily\s+unavailable",
        r"\bECONNRESET\b",
        r"\bETIMEDOUT\b",
        r"\bECONNREFUSED\b",
        r"\bENETUNREACH\b",
        r"\b502\b|\b503\b|\b504\b",
        r"bad\s+gateway",
        r"gateway\s+timeout",
        r"service\s+unavailable",
        r"handshake\s+timeout",
        r"SSLError",
        r"Max retries exceeded",
        r"RemoteDisconnected",
        r"Read timed out",
    )
)

_EXIT_CODE = re.compile(r"exit_code\s*[:=]\s*(-?\d+)", re.IGNORECASE)


def classify_tool_outcome(content: str | None) -> ErrorClass:
    """
    根据工具返回文本判定 ok / transient / logic。

    规则顺序：
    1. 命中瞬时关键词 / timed_out=true → transient
    2. 契约失败（error:）或非 0 exit_code → logic
    3. 其余视为 ok
    """
    text = str(content if content is not None else "")
    if not text.strip():
        return "ok"

    for pat in _TRANSIENT_PATTERNS:
        if pat.search(text):
            return "transient"

    m = _EXIT_CODE.search(text)
    if m is not None and int(m.group(1)) != 0:
        return "logic"

    if not tool_result_is_success("", text):
        return "logic"

    return "ok"
