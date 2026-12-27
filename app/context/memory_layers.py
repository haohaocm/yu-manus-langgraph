"""
MEM-LAYERS：三类记忆的字段约定（短期 / 会话策略 / 运行日志）。

本模块只提供「短期」字段名单与开跑重置 patch，不负责落盘。
会话晋升见 M2；投影契约见 M3。
"""

from __future__ import annotations

from typing import Any

# 本轮 run 的短期记忆：过程追加；开跑/续聊换 run_id 时重置。
# 不含 messages（账本过程写，结束再晋升）与 suppressed_run_ids（会话策略，续聊保留）。
SHORT_TERM_KEYS: frozenset[str] = frozenset(
    {
        "run_id",
        "step",
        "step_logs",
        "status",
        "final_answer",
        "end_reason",
        "verification",
        "verification_reason",
        "persist_run_done",
        "plan",
        "plan_skipped",
        "plan_step_index",
        "plan_status",
        "plan_version",
        "replan_count",
        "plan_blockers",
        "step_retry_count",
        "last_eval",
        "plan_acceptance",
        "last_task_verify",
        "edit_gate_blocks",
        "completion_judge_blocks",
        "route_tier",
        "plan_verify_files",
        "explore_last_report",
        "query_rewrite_text",
        "query_rewrite_need_clarify",
        "query_rewrite_clarify_question",
        "query_rewrite_source",
        "query_rewrite_reason",
        "query_rewrite_confidence",
        "plan_clf_need",
        "plan_clf_reason",
        "plan_clf_source",
        "plan_clf_confidence",
        "task_type",
        "task_type_reason",
        "task_type_source",
        "attachment_refs",
    }
)


def short_term_reset_values(*, run_id: str = "") -> dict[str, Any]:
    """
    构造本轮短期记忆的初值（开跑或续聊换 run 时写入）。

    不包含 messages / suppressed_run_ids / 滚动摘要等会话侧字段。
    """
    rid = (run_id or "").strip()
    return {
        "run_id": rid,
        "step": 0,
        "step_logs": [],
        "status": "running",
        "final_answer": "",
        "end_reason": "",
        "verification": "",
        "verification_reason": "",
        "persist_run_done": False,
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "plan_status": [],
        "plan_version": 0,
        "replan_count": 0,
        "plan_blockers": "",
        "step_retry_count": 0,
        "last_eval": {},
        "plan_acceptance": [],
        "last_task_verify": {},
        "edit_gate_blocks": 0,
        "completion_judge_blocks": 0,
        "route_tier": "",
        "plan_verify_files": [],
        "explore_last_report": {},
        "query_rewrite_text": "",
        "query_rewrite_need_clarify": False,
        "query_rewrite_clarify_question": "",
        "query_rewrite_source": "",
        "query_rewrite_reason": "",
        "query_rewrite_confidence": "",
        "plan_clf_need": False,
        "plan_clf_reason": "",
        "plan_clf_source": "",
        "plan_clf_confidence": "",
        "task_type": "general",
        "task_type_reason": "",
        "task_type_source": "",
        "attachment_refs": [],
    }
