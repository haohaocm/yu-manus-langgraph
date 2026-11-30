"""
验证环（挂在 tools 内）：评价 → 通过则推进；失败则累加重试，达上限标 failed。
"""

from __future__ import annotations

from typing import Any, Iterable

from langchain_core.language_models.chat_models import BaseChatModel

from app.evaluation.evaluate import EvalResult, evaluate_tool_batch
from app.plan.models import Plan
from app.plan.progress import advance_one_success, mark_current_failed


def update_plan_after_tools_with_eval(
    state: dict[str, Any] | None,
    tool_results: Iterable[Any],
    *,
    max_retries: int = 3,
    advance_mode: str = "eval_pass",
    light_read_gate: bool = True,
    llm: BaseChatModel | None = None,
    llm_judge_enabled: bool = False,
) -> dict[str, Any]:
    """
    结合评价更新 plan 相关 state 补丁。

    - ``advance_mode=tool_success``：退回仅契约成功即推进（旧行为封装在 progress）
    - ``advance_mode=eval_pass``：评价通过才推进；失败累加 ``step_retry_count``，
      达 ``max_retries`` 则标 failed（交给 replan 路由）
    - ``light_read_gate``：纯读工具只做 tool_ok（V7）
    - ``llm`` / ``llm_judge_enabled``：V8 可选模型裁判
    """
    from app.plan.progress import advance_plan_from_state

    raw = state or {}
    mode = (advance_mode or "eval_pass").strip().lower()
    if mode == "tool_success":
        patch = advance_plan_from_state(raw, tool_results)
        if patch:
            patch["step_retry_count"] = 0
            patch["last_eval"] = {
                "passed": True,
                "reason": "tool_success mode",
                "rule": "tool_ok",
                "step_index": int(raw.get("plan_step_index") or 0),
            }
        return patch

    plan = Plan.from_state(raw)
    if plan.skipped:
        return {}

    retry = int(raw.get("step_retry_count") or 0)
    acc_list = list(raw.get("plan_acceptance") or [])
    batch = evaluate_tool_batch(
        plan,
        list(tool_results),
        plan_acceptance=acc_list,
        light_read_gate=bool(light_read_gate),
        llm=llm,
        llm_judge_enabled=bool(llm_judge_enabled),
    )
    if not batch:
        return {
            "step_retry_count": retry,
            "last_eval": {
                "passed": True,
                "reason": "no non-terminate tools",
                "rule": "skip",
                "step_index": int(plan.step_index),
            },
        }

    current = plan
    last = EvalResult(True, "ok", rule="tool_ok")
    for name, _content, er in batch:
        last = er
        if not er.passed:
            retry += 1
            updates = current.to_state_updates()
            updates["step_retry_count"] = retry
            updates["last_eval"] = {
                **er.as_dict(),
                "step_index": int(current.step_index),
                "tool": name,
            }
            updates["plan_blockers"] = er.reason[:500]
            if retry >= max(1, int(max_retries)):
                failed = mark_current_failed(current)
                updates.update(failed.to_state_updates())
                updates["step_retry_count"] = retry
                updates["last_eval"]["reason"] = (
                    f"{er.reason} (retries={retry}>={max_retries})"
                )
            return updates

        current = advance_one_success(current)
        retry = 0

    updates = current.to_state_updates()
    updates["step_retry_count"] = 0
    updates["last_eval"] = {
        **last.as_dict(),
        "step_index": int(plan.step_index),
    }
    return updates
