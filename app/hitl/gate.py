"""
CA-6 / HITL-DYN：给工具包一层闸门——执行前按 policy 分级，需批则 interrupt。

==============================================================================
拒绝之后会发生什么？
------------------------------------------------------------------------------
1. 人点「拒绝」→ ``Command(resume={decision: reject})`` 回到本包装函数
2. 包装函数**不调用**真正副作用，返回：
   ``error: user rejected ...``
3. 成为 ToolMessage → tools → reason：模型可换路径
==============================================================================
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt

from app.config import Settings, get_settings
from app.hitl.diff_preview import apply_approved_tool, build_hitl_proposal
from app.hitl.policy import HitlDecision

# 这些工具策略恒为 allow_auto，跳过包装以减少开销（仍可被直接调用）
_HITL_SKIP_WRAP_NAMES = frozenset(
    {
        "read_file",
        "list_dir",
        "grep",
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


def _normalize_resume(decision: Any) -> tuple[bool, str]:
    """把 resume 载荷收成 (approved, note)。"""
    if decision is True or decision == "approve":
        return True, ""
    if decision is False or decision == "reject":
        return False, ""
    if isinstance(decision, dict):
        raw = str(decision.get("decision") or "").strip().lower()
        note = str(decision.get("note") or "")
        return raw in {"approve", "approved", "yes", "ok"}, note
    return False, ""


def should_wrap_tool_for_hitl(tool_name: str) -> bool:
    """
    是否应对该工具套 HITL 包装。

    跳过已知只读/控制类；其余（写、shell、mcp_call*、未知动态名）都包，
    具体放行/要批/硬拒由 ``classify_tool_call`` 在调用时决定。
    """
    name = (tool_name or "").strip()
    if not name:
        return False
    return name not in _HITL_SKIP_WRAP_NAMES


def wrap_tool_with_hitl(tool: BaseTool, *, settings: Settings | None = None) -> BaseTool:
    """
    包装单个工具：调用时先 policy；need_approve 则 ``interrupt``；approve 后才副作用。

    HITL 关闭或不在包装范围（只读/控制）→ 原样返回。
    """
    s = settings or get_settings()
    name = tool.name
    if not s.hitl_enabled or not should_wrap_tool_for_hitl(name):
        return tool

    description = tool.description or name
    args_schema = getattr(tool, "args_schema", None)
    # 闭包抓住「裸」工具，批准后可 invoke（MCP 等）
    inner = tool

    def _run(**kwargs: Any) -> str:
        """
        实际被 ToolNode 调用：提案 → 硬拒 / 自动 / interrupt → 批准执行或拒绝 error。
        """
        proposal = build_hitl_proposal(name, kwargs, settings=s)
        verdict = proposal.verdict

        if verdict.decision == HitlDecision.HARD_DENY:
            return f"error: hard_deny: {proposal.error or verdict.reason}"

        if verdict.decision == HitlDecision.ALLOW_AUTO:
            return str(inner.invoke(kwargs))

        # need_approve：把提案抛给前端；图在此挂起直到 resume
        resumed = interrupt(proposal.to_dict())
        approved, note = _normalize_resume(resumed)
        if not approved:
            return (
                f"error: user rejected tool {name}."
                + (f" note={note}." if note else "")
                + " Please choose another approach or ask the user."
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


def wrap_tools_with_hitl(tools: list, *, settings: Settings | None = None) -> list:
    """对工具列表套 HITL 闸：跳过只读/控制，包装写/shell/MCP/未知动态工具。"""
    s = settings or get_settings()
    return [wrap_tool_with_hitl(t, settings=s) for t in tools]
