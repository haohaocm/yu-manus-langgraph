"""
评价域：规则验收、验证环、任务级收工门禁。

与 ``app.plan`` 平级：plan 管清单与进度原语，本包管「是否业务合格」。
"""

from app.evaluation.evaluate import (
    HEAVY_ACCEPTANCE_TYPES,
    LIGHT_READ_TOOLS,
    EvalResult,
    acceptance_for_step,
    default_acceptance_for_tool,
    evaluate_tool_batch,
    evaluate_tool_result,
    is_heavy_acceptance,
    is_light_read_tool,
)
from app.evaluation.error_class import ErrorClass, classify_tool_outcome
from app.evaluation.llm_judge import parse_llm_judge_output, run_llm_judge
from app.evaluation.tool_failure_feedback import (
    build_tool_failure_record,
    build_tool_failure_records,
    format_tool_failed_block,
    hint_for_tool_failure,
    truncate_failure_text,
)
from app.evaluation.transient_retry import retry_transient_tool_messages
from app.evaluation.verify_loop import update_plan_after_tools_with_eval
from app.evaluation.verify_task import (
    VERIFICATION_VALUES,
    VerificationOutcome,
    VerificationStatus,
    VerifyTaskResult,
    resolve_verification_state,
    verify_edit_evidence,
    verify_task,
)

__all__ = [
    "EvalResult",
    "default_acceptance_for_tool",
    "acceptance_for_step",
    "evaluate_tool_result",
    "evaluate_tool_batch",
    "update_plan_after_tools_with_eval",
    "VerifyTaskResult",
    "VerificationOutcome",
    "VerificationStatus",
    "VERIFICATION_VALUES",
    "resolve_verification_state",
    "verify_task",
    "verify_edit_evidence",
    "ErrorClass",
    "classify_tool_outcome",
    "retry_transient_tool_messages",
    "build_tool_failure_record",
    "build_tool_failure_records",
    "format_tool_failed_block",
    "hint_for_tool_failure",
    "truncate_failure_text",
    "LIGHT_READ_TOOLS",
    "HEAVY_ACCEPTANCE_TYPES",
    "is_light_read_tool",
    "is_heavy_acceptance",
    "parse_llm_judge_output",
    "run_llm_judge",
]
