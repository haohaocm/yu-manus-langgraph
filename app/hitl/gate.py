"""
CA-6 / HITL-DYN / S1-T0：工具授权闸门——执行前按统一策略分级，需批则 interrupt。

==============================================================================
S1-T0 增强点：
1. 提案阶段透出统一动作类别（category）、授权来源（policy_source）与参数摘要（action_digest）。
2. 人点批准后，若 resume 携带了审批摘要/时间戳或外部 grant_id，先校验摘要一致且未过期；
   随后签发并消费一次强绑定（参数摘要 + 工作区 + 任务 + TTL）的 ApprovalGrant，
   经统一引擎 ``evaluate_action`` 二次复核通过后才触发写盘/Shell/MCP 副作用。
3. 拒绝或校验失败时直接返回 ``error: ...``，保证零副作用。
==============================================================================
"""

from __future__ import annotations

import time
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt

from app.config import Settings, get_settings
from app.hitl.diff_preview import apply_approved_tool, build_hitl_proposal
from app.hitl.policy import HitlDecision
from app.hitl.unified_policy import (
    ActionSource,
    ApprovalStore,
    PolicyDecision,
    describe_tool_action,
    evaluate_action,
    get_approval_store,
)

# 这些工具策略恒为 allow_auto，跳过包装以减少开销（仍可被直接调用）
_HITL_SKIP_WRAP_NAMES = frozenset(
    {
        "workspace_info",
        "semantic_search",
        "explore_codebase",
        "mcp_list_tools",
        "mcp_tool_schema",
        "terminate",
        "add",
        "echo",
    }
)

# 批准后走专用 apply（写盘/shell）；其余（含 mcp_call）调原 tool.invoke
_APPLY_APPROVED_NAMES = frozenset({"write_file", "str_replace", "run_shell"})


def _normalize_resume(decision: Any) -> tuple[bool, str, dict[str, Any]]:
    """
    把 resume 载荷收成 ``(approved, note, extra)``。

    ``extra`` 保留可选的 ``approved_digest`` / ``approved_at`` / ``grant_id`` / ``task_id`` / ``run_id``，
    用于 S1-T0 执行前绑定复核。
    """
    if decision is True or decision == "approve":
        return True, "", {}
    if decision is False or decision == "reject":
        return False, "", {}
    if isinstance(decision, dict):
        raw = str(decision.get("decision") or "").strip().lower()
        note = str(decision.get("note") or "")
        extra = {
            "approved_digest": str(decision.get("approved_digest") or "").strip(),
            "approved_at": decision.get("approved_at"),
            "grant_id": str(decision.get("grant_id") or "").strip(),
            "task_id": str(decision.get("task_id") or "").strip(),
            "run_id": str(decision.get("run_id") or "").strip(),
        }
        return raw in {"approve", "approved", "yes", "ok"}, note, extra
    return False, "", {}


def should_wrap_tool_for_hitl(tool_name: str) -> bool:
    """
    是否应对该工具套 HITL 包装。

    跳过 workspace_info 等恒自动工具；``read_file`` / ``list_dir`` / ``grep``
    也包装，以便敏感路径 ``hard_deny``（方案 A：根外普通读仍自动）。
    其余（写、shell、mcp_call*、未知动态名）都包。
    """
    name = (tool_name or "").strip()
    if not name:
        return False
    return name not in _HITL_SKIP_WRAP_NAMES


def wrap_tool_with_hitl(
    tool: BaseTool,
    *,
    settings: Settings | None = None,
    approval_store: ApprovalStore | None = None,
) -> BaseTool:
    """
    包装单个工具：调用时先走统一策略；need_approve 则 ``interrupt``；
    approve 后经绑定式审批凭证二次复核通过才执行副作用。

    HITL 关闭或不在包装范围（只读/控制）→ 原样返回。
    """
    s = settings or get_settings()
    store = approval_store or get_approval_store()
    name = tool.name
    if not s.hitl_enabled or not should_wrap_tool_for_hitl(name):
        return tool

    description = tool.description or name
    args_schema = getattr(tool, "args_schema", None)
    # 闭包抓住「裸」工具，批准后可 invoke（MCP 等）
    inner = tool

    def _run(**kwargs: Any) -> str:
        """
        实际被 ToolNode 调用：提案 → 硬拒 / 自动 / interrupt → 绑定凭证复核 → 执行或零副作用报错。
        """
        proposal = build_hitl_proposal(name, kwargs, settings=s)
        verdict = proposal.verdict

        if verdict.decision == HitlDecision.HARD_DENY:
            return f"error: hard_deny: {proposal.error or verdict.reason}"

        if verdict.decision == HitlDecision.ALLOW_AUTO:
            return str(inner.invoke(kwargs))

        # need_approve：把含 action_digest / policy_source 的提案抛给前端；图在此挂起直到 resume
        resumed = interrupt(proposal.to_dict())
        approved, note, extra = _normalize_resume(resumed)
        if not approved:
            return (
                f"error: user rejected tool {name}."
                + (f" note={note}." if note else "")
                + " Please choose another approach or ask the user."
            )

        # S1-T0：执行前核验审批绑定（摘要、有效期、工作区、任务归属）
        descriptor = describe_tool_action(
            name,
            kwargs,
            source=ActionSource.AGENT_TOOL,
            workspace_root=proposal.meta.get("workspace_root") or None,
            task_id=extra.get("task_id") or "",
            run_id=extra.get("run_id") or "",
            settings=s,
        )
        expected_digest = descriptor.args_digest
        approved_digest = extra.get("approved_digest") or ""
        if approved_digest and approved_digest != expected_digest:
            return (
                f"error: approval digest mismatch for tool {name}; "
                "parameters changed and re-approval is required."
            )

        ttl_sec = float(getattr(s, "policy_approval_ttl_sec", 300.0))
        approved_at = extra.get("approved_at")
        if approved_at is not None:
            try:
                approved_ts = float(approved_at)
            except (TypeError, ValueError):
                return f"error: invalid approval timestamp for tool {name}; re-approval required."
            if time.time() - approved_ts >= ttl_sec:
                return (
                    f"error: approval expired for tool {name} (ttl={ttl_sec}s); "
                    "re-approval is required."
                )

        grant_id = extra.get("grant_id") or ""
        if not grant_id:
            grant = store.issue(
                descriptor,
                ttl_sec=ttl_sec,
                max_uses=1,
                note=note,
                settings=s,
            )
            grant_id = grant.grant_id

        recheck = evaluate_action(
            descriptor,
            settings=s,
            approval_store=store,
            grant_id=grant_id,
            consume_grant=True,
        )
        if recheck.decision != PolicyDecision.ALLOW:
            return (
                f"error: approval verification failed for tool {name}: {recheck.reason}"
            )

        if name in _APPLY_APPROVED_NAMES:
            return apply_approved_tool(name, kwargs, settings=s)
        # MCP / 其它动态工具：执行被包装的原实现
        return str(inner.invoke(kwargs))

    meta: dict[str, Any] = {
        "func": _run,
        "name": name,
        "description": description,
    }
    if args_schema is not None:
        meta["args_schema"] = args_schema
    return StructuredTool.from_function(**meta)


def wrap_tools_with_hitl(
    tools: list,
    *,
    settings: Settings | None = None,
    approval_store: ApprovalStore | None = None,
) -> list:
    """对工具列表套 HITL 闸：跳过只读/控制，包装写/shell/MCP/未知动态工具。"""
    s = settings or get_settings()
    return [
        wrap_tool_with_hitl(t, settings=s, approval_store=approval_store)
        for t in tools
    ]
