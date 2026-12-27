"""
CA-6 S1 / S1-T0：HITL 策略适配层（底层已收口至 ``app.hitl.unified_policy``）。

==============================================================================
本模块保留原有 ``HitlDecision`` / ``HitlVerdict`` / ``classify_tool_call`` /
``match_shell_blacklist`` / ``looks_readonly_mcp_call`` 全部公共接口与语义，
内部统一委托给 ``unified_policy.describe_tool_action`` + ``evaluate_action``，
使 Agent 工具、工作区 API、Shell 与 MCP 共享同一授权事实源。
==============================================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from app.hitl.unified_policy import (
    ActionCategory,
    ActionSource,
    CONTROL_TOOLS as _CONTROL_TOOLS,
    FS_READ_TOOLS as _FS_READ_TOOLS,
    MCP_MUTATING_TOOLS as _MCP_MUTATING_TOOLS,
    PolicyDecision,
    PolicyResult,
    READONLY_TOOLS as _READONLY_TOOLS,
    SHELL_DENY_REGEXES as _SHELL_DENY_REGEXES,
    SHELL_DENY_SUBSTRINGS as _SHELL_DENY_SUBSTRINGS,
    SHELL_TOOLS as _SHELL_TOOLS,
    WRITE_TOOLS as _WRITE_TOOLS,
    describe_tool_action,
    evaluate_action,
    match_shell_blacklist,
)


class HitlDecision(str, Enum):
    """单次 tool_call 的策略结论（字符串枚举，便于 JSON/SSE 序列化）。"""

    ALLOW_AUTO = "allow_auto"
    NEED_APPROVE = "need_approve"
    HARD_DENY = "hard_deny"


def policy_decision_to_hitl(decision: PolicyDecision) -> HitlDecision:
    """将统一策略三态（allow / ask / deny）映射为旧 HITL 三态枚举。"""
    if decision == PolicyDecision.ALLOW:
        return HitlDecision.ALLOW_AUTO
    if decision == PolicyDecision.DENY:
        return HitlDecision.HARD_DENY
    return HitlDecision.NEED_APPROVE


def hitl_decision_to_policy(decision: HitlDecision) -> PolicyDecision:
    """将旧 HITL 三态枚举映射为统一策略三态（allow / ask / deny）。"""
    if decision == HitlDecision.ALLOW_AUTO:
        return PolicyDecision.ALLOW
    if decision == HitlDecision.HARD_DENY:
        return PolicyDecision.DENY
    return PolicyDecision.ASK


@dataclass(frozen=True)
class HitlVerdict:
    """
    策略引擎的完整输出。

    - decision：三选一结论（allow_auto / need_approve / hard_deny）
    - reason：给人/给日志看的短说明（拒绝时也应回喂模型）
    - risk：粗分风险标签，方便前端着色（write / shell / network / mcp / blocked / none）
    - category / policy_source / action_digest：S1-T0 统一策略追溯字段（默认空串以兼容旧构造）
    """

    decision: HitlDecision
    reason: str
    risk: str = "none"
    category: str = ""
    policy_source: str = ""
    action_digest: str = ""


def policy_result_to_verdict(result: PolicyResult) -> HitlVerdict:
    """将统一授权裁决 ``PolicyResult`` 转为兼容旧接口的 ``HitlVerdict``。"""
    return HitlVerdict(
        decision=policy_decision_to_hitl(result.decision),
        reason=result.reason,
        risk=result.risk,
        category=result.category.value,
        policy_source=result.policy_source,
        action_digest=result.action_digest,
    )


def _match_shell_blacklist(command: str) -> str | None:
    """内部别名：与 ``match_shell_blacklist`` 相同。"""
    return match_shell_blacklist(command)


def looks_readonly_mcp_call(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    schema: Mapping[str, Any] | str | None = None,
) -> bool:
    """
    单笔 MCP 调用是否像只读（与统一策略 Engine 同一套裁决：READ 且 ALLOW 即只读）。

    供 ``mcp_call_many`` 分段并发（MCP-PAR T0）使用：只读的可并发，其余一律当写、按原顺序单独执行。
    看不出只读 → False（偏严）。
    """
    desc = describe_tool_action(
        "mcp_call",
        {"name": (tool_name or "").strip(), "arguments": dict(args or {})},
        source=ActionSource.MCP,
        schema=schema,
    )
    res = evaluate_action(desc, hitl_enabled=True)
    return res.decision == PolicyDecision.ALLOW and res.category == ActionCategory.READ


def classify_tool_call(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    hitl_enabled: bool = True,
    hitl_trust_workspace_writes: bool = True,
    hitl_trust_workspace_shell: bool = True,
    workspace_root: Path | None = None,
    schema: Mapping[str, Any] | str | None = None,
    network_shell_require_approval: bool | None = None,
) -> HitlVerdict:
    """
    判定一次工具调用是否自动执行、需要人工批准、或硬拒绝。

    底层委托给 ``app.hitl.unified_policy.evaluate_action``，保证与工作区 API、
    Shell 与 MCP 入口采用完全一致的授权逻辑。
    """
    desc = describe_tool_action(
        tool_name,
        args,
        source=ActionSource.AGENT_TOOL,
        workspace_root=workspace_root,
        schema=schema,
    )
    res = evaluate_action(
        desc,
        hitl_enabled=hitl_enabled,
        trust_workspace_writes=hitl_trust_workspace_writes,
        trust_workspace_shell=hitl_trust_workspace_shell,
        network_shell_require_approval=network_shell_require_approval,
    )
    return policy_result_to_verdict(res)


__all__ = [
    "HitlDecision",
    "HitlVerdict",
    "classify_tool_call",
    "hitl_decision_to_policy",
    "looks_readonly_mcp_call",
    "match_shell_blacklist",
    "policy_decision_to_hitl",
    "policy_result_to_verdict",
    "_CONTROL_TOOLS",
    "_FS_READ_TOOLS",
    "_MCP_MUTATING_TOOLS",
    "_READONLY_TOOLS",
    "_SHELL_DENY_REGEXES",
    "_SHELL_DENY_SUBSTRINGS",
    "_SHELL_TOOLS",
    "_WRITE_TOOLS",
]
