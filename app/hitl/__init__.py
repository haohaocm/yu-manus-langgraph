"""
CA-6 / S1-T0 HITL（Human-in-the-Loop，人在回路）与统一授权策略包。

模块结构：
1. ``unified_policy.py`` —— 跨入口统一动作描述、五类动作裁决与绑定式审批凭证库（S1-T0）
2. ``policy.py`` —— 兼容既有 HITL 三态接口的适配层（底层委托给 unified_policy）
3. ``diff_preview.py`` —— 算出 diff/preview；批准后 ``apply_approved_tool`` 才写盘
4. ``gate.py`` —— interrupt/resume 与执行前凭证复核闸门
"""

from app.hitl.diff_preview import (
    HitlProposal,
    apply_approved_tool,
    build_hitl_proposal,
    build_unified_diff,
)
from app.hitl.gate import wrap_tool_with_hitl, wrap_tools_with_hitl
from app.hitl.policy import (
    HitlDecision,
    HitlVerdict,
    classify_tool_call,
)
from app.hitl.unified_policy import (
    ActionCategory,
    ActionDescriptor,
    ActionSource,
    ApprovalGrant,
    ApprovalStore,
    PolicyDecision,
    PolicyResult,
    compute_action_digest,
    describe_mcp_action,
    describe_shell_action,
    describe_tool_action,
    describe_workspace_api_action,
    evaluate_action,
    get_approval_store,
)

__all__ = [
    "ActionCategory",
    "ActionDescriptor",
    "ActionSource",
    "ApprovalGrant",
    "ApprovalStore",
    "PolicyDecision",
    "PolicyResult",
    "compute_action_digest",
    "describe_mcp_action",
    "describe_shell_action",
    "describe_tool_action",
    "describe_workspace_api_action",
    "evaluate_action",
    "get_approval_store",
    "HitlDecision",
    "HitlVerdict",
    "HitlProposal",
    "classify_tool_call",
    "build_hitl_proposal",
    "build_unified_diff",
    "apply_approved_tool",
    "wrap_tool_with_hitl",
    "wrap_tools_with_hitl",
]
