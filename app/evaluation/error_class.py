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

# shell 非 0 退出时只认明确的网络类故障：命令输出里常有业务词 timeout / 行号 502，
# 泛化的 timeout 与裸状态码不参与；shell 自身超时由 timed_out=true 表达
_SHELL_NETWORK_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"connection\s+refused",
        r"connection\s+reset",
        r"connection\s+aborted",
        r"network\s+is\s+unreachable",
        r"temporary\s+failure\s+in\s+name\s+resolution",
        r"temporarily\s+unavailable",
        r"\bECONNRESET\b",
        r"\bETIMEDOUT\b",
        r"\bECONNREFUSED\b",
        r"\bENETUNREACH\b",
        r"bad\s+gateway",
        r"gateway\s+timeout",
        r"service\s+unavailable",
        r"SSLError",
        r"Max retries exceeded",
        r"RemoteDisconnected",
        r"Read timed out",
    )
)

# 本地文件工具失败时只认系统级超时 / 资源暂不可用写法（错误头里常带文件名，如 timeout.py）
_LOCAL_TRANSIENT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"TimeoutError",
        r"timed\s+out",
        r"\bETIMEDOUT\b",
        r"temporarily\s+unavailable",
        r"resource\s+busy",
    )
)

# 本地文件类工具：成功结果是磁盘内容 / 列表，不可能是网络瞬时故障
_LOCAL_FS_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "str_replace",
        "list_dir",
        "grep",
        "workspace_info",
        "semantic_search",
    }
)

_TIMED_OUT_TRUE = re.compile(r"timed_out\s*=\s*true", re.IGNORECASE)
_EXIT_CODE = re.compile(r"exit_code\s*[:=]\s*(-?\d+)", re.IGNORECASE)


def _matches_any(patterns: tuple[re.Pattern[str], ...], text: str) -> bool:
    """文本是否命中任一正则。"""
    return any(p.search(text) for p in patterns)


def classify_tool_outcome(content: str | None, tool_name: str | None = None) -> ErrorClass:
    """
    根据工具返回文本判定 ok / transient / logic。

    规则顺序：
    1. ``timed_out=true`` → transient
    2. 带 ``exit_code`` 的 shell 结果：0 → ok；非 0 时命中网络类关键词 → transient，否则 logic
    3. 本地文件工具（``tool_name`` 属 read_file / grep 等）：成功 → ok；
       失败时只看首行错误头是否为系统级超时（TimeoutError / timed out 等）
    4. 其它（MCP / 未知工具）：全文命中瞬时关键词 → transient；契约失败 → logic；其余 ok

    ``tool_name`` 可省略（兼容旧调用）；省略时按第 4 条处理无 exit_code 的结果。
    业务内容里出现 ``timeout`` 等字样（如读到含 timeout 配置的源码）不会再误判为瞬时故障。
    """
    text = str(content if content is not None else "")
    if not text.strip():
        return "ok"

    if _TIMED_OUT_TRUE.search(text):
        return "transient"

    first = text.strip().splitlines()[0]
    m = _EXIT_CODE.search(text)
    if m is not None:
        if int(m.group(1)) == 0:
            return "ok" if tool_result_is_success("", text) else "logic"
        return "transient" if _matches_any(_SHELL_NETWORK_PATTERNS, text) else "logic"

    name = (tool_name or "").strip()
    if name in _LOCAL_FS_TOOLS:
        if tool_result_is_success(name, text):
            return "ok"
        return "transient" if _matches_any(_LOCAL_TRANSIENT_PATTERNS, first) else "logic"

    if _matches_any(_TRANSIENT_PATTERNS, text):
        return "transient"
    if not tool_result_is_success("", text):
        return "logic"
    return "ok"
