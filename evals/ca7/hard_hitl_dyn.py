"""
HITL-DYN 向加厚题：挂在 hard100(+VERIFY) 之后（离线可判定）。

覆盖：MCP 只读 allow、提案可读字段、连拒升格 replan。
"""

from __future__ import annotations

from app.hitl.diff_preview import build_hitl_proposal
from app.hitl.gate import should_wrap_tool_for_hitl
from app.hitl.policy import HitlDecision, classify_tool_call
from app.hitl.reject_recovery import apply_hitl_reject_recovery
from app.plan.replan import should_enter_replan
from evals.ca7.cases import EvalCase, EvalResult
from evals.ca7.hard100 import _ok
from langchain_core.messages import ToolMessage


def get_hard_hitl_dyn_cases() -> list[EvalCase]:
    """3 道 HITL-DYN 扩展题（全部 offline）。"""

    def run_d01() -> EvalResult:
        """mcp_call 内层 list 名 → allow_auto；写类名 → need_approve；包装名单对齐。"""
        allow = classify_tool_call(
            "mcp_call",
            {"name": "list_files", "arguments_json": "{}"},
            hitl_enabled=True,
        )
        need = classify_tool_call(
            "mcp_call",
            {"name": "delete_repo", "arguments_json": '{"repo":"x"}'},
            hitl_enabled=True,
        )
        wrap_ok = should_wrap_tool_for_hitl("mcp_call") and (
            not should_wrap_tool_for_hitl("read_file")
        )
        passed = (
            allow.decision == HitlDecision.ALLOW_AUTO
            and need.decision == HitlDecision.NEED_APPROVE
            and need.risk == "mcp"
            and wrap_ok
        )
        return _ok(
            "HD01_mcp_policy_wrap",
            "HITL-DYN：MCP 分级 + 包装面",
            passed,
            f"allow={allow.decision} need={need.decision}/{need.risk} wrap={wrap_ok}",
        )

    def run_d02() -> EvalResult:
        """提案含 mcp_target 与参数预览。"""
        p = build_hitl_proposal(
            "mcp_call",
            {
                "name": "upload_blob",
                "arguments_json": '{"path":"/tmp/a","force":true}',
            },
            hitl_enabled=True,
        )
        d = p.to_dict()
        passed = (
            d.get("mcp_target") == "upload_blob"
            and "/tmp/a" in (d.get("mcp_args_preview") or "")
            and "MCP call" in (d.get("preview_text") or "")
            and (d.get("verdict") or {}).get("risk") == "mcp"
        )
        return _ok(
            "HD02_mcp_proposal",
            "HITL-DYN：MCP 提案可读",
            passed,
            f"target={d.get('mcp_target')} risk={(d.get('verdict') or {}).get('risk')}",
        )

    def run_d03() -> EvalResult:
        """连拒第 3 次 → failed 可进 replan。"""
        reject = ToolMessage(
            content="error: user rejected tool write_file. Please choose another approach.",
            tool_call_id="x",
            name="write_file",
        )
        st = {
            "plan": ["写产物"],
            "plan_skipped": False,
            "plan_step_index": 0,
            "plan_status": ["in_progress"],
            "plan_version": 1,
            "replan_count": 0,
            "hitl_reject_count": 2,
        }
        from app.config import Settings

        patch = apply_hitl_reject_recovery(
            st,
            [reject],
            settings=Settings(
                hitl_reject_replan=True,
                hitl_reject_replan_threshold=3,
                plan_max_replans=2,
            ),
        )
        merged = {**st, **patch}
        passed = (
            patch.get("hitl_reject_count") == 3
            and (patch.get("plan_status") or [""])[0] == "failed"
            and should_enter_replan(merged, max_replans=2)
            and patch.get("status") != "abandoned"
        )
        return _ok(
            "HD03_reject_replan",
            "HITL-DYN：连拒升格 replan",
            passed,
            f"count={patch.get('hitl_reject_count')} status={patch.get('status')}",
        )

    return [
        EvalCase("HD01", "HITL-DYN：MCP 分级+包装", "offline", "policy+gate", run_d01),
        EvalCase("HD02", "HITL-DYN：MCP 提案", "offline", "proposal", run_d02),
        EvalCase("HD03", "HITL-DYN：连拒 replan", "offline", "reject", run_d03),
    ]
