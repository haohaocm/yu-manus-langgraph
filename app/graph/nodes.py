"""图节点与路由：reason（思考）/ tools（执行）/ summarize（总结）。"""

from __future__ import annotations

from typing import Any, Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.prebuilt import ToolNode

from app.config import get_settings
from app.context.credibility import apply_cred_to_tool_messages, format_cred_usage_hint
from app.context.dump import dump_projected_messages
from app.context.memories import SessionMemory
from app.context.project import build_model_context
from app.context.token_budget import trim_messages_to_budget
from app.evaluation.tool_failure_feedback import (
    build_tool_failure_records,
    format_tool_failed_block,
)
from app.graph.ending import (
    TERMINAL,
    on_budget_exceeded,
    on_cancelled,
    on_terminate,
    on_text_only_finish,
    parse_terminate_from_tool_content,
    should_end,
)
from app.classify import classify_plan_need
from app.plan import (
    Plan,
    build_replan_human_message,
    describe_failed_step,
    effective_user_task,
    first_user_text,
    format_plan_context,
    parse_plan_output,
    should_enter_replan,
)
from app.rewrite import rewrite_query
from app.tools.explore_tools import (
    get_last_explore_report,
    parse_explore_report_from_tool_content,
)
from app.evaluation import update_plan_after_tools_with_eval, verify_task
from app.evaluation.transient_retry import retry_transient_tool_messages
from app.hitl.reject_recovery import apply_hitl_reject_recovery
from app.tools.path_sandbox import get_workspace_root
from app.tools.tool_batch_scheduler import invoke_tool_node_path_aware
from app.prompts import (
    NEXT_STEP_PROMPT,
    PLAN_PROMPT,
    REPLAN_PROMPT,
    SUMMARIZE_PROMPT,
    SYSTEM_PROMPT,
    is_reason_control_human,
)
from app.context.long_mem import format_long_mem_reason_block
from app.tools.fs_tools import format_workspace_fact_line


def _message_content_text(content: object) -> str:
    """把 LLM chunk/消息的 content 收成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def _emit_summarize_token(delta: str) -> None:
    """
    SSE-TOK：经 LangGraph StreamWriter 推送 summarize 正文增量。

    在 ``stream_mode`` 含 ``custom`` 时客户端能收到；``invoke`` 路径下写入会被丢弃。
    """
    if not delta:
        return
    try:
        writer = get_stream_writer()
    except RuntimeError:
        return
    writer({"type": "token", "node": "summarize", "delta": delta})


def _summarize_via_stream(llm: BaseChatModel, prompt: list) -> str:
    """用 ``llm.stream`` 生成总结全文，边生成边 ``_emit_summarize_token``。"""
    parts: list[str] = []
    for chunk in llm.stream(prompt):
        delta = _message_content_text(getattr(chunk, "content", None))
        if not delta:
            continue
        parts.append(delta)
        _emit_summarize_token(delta)
    return "".join(parts).strip()

_TERMINAL_FOR_SUMMARIZE = frozenset(
    {
        "completed",
        "abandoned",
        "budget_exceeded",
        "cancelled",
        "finished",
        "error",
    }
)


def make_reason_node(model: BaseChatModel, tools: list):
    """
    工厂：生成 reason 节点闭包。

    对齐 Java ToolCallAgent.think：
    - 每轮追加 NEXT_STEP_PROMPT
    - bind_tools 后由模型决定是否调用工具
    - 无 tool_calls → completed（随后 summarize）
    - 步数超限 → budget_exceeded
    """
    llm_with_tools = model.bind_tools(tools)

    def reason(state: dict, config: Optional[RunnableConfig] = None) -> dict:
        """思考一步；若已置取消旗标则写 cancelled 并跳过模型。"""
        conf = (config or {}).get("configurable") or {}
        tid = str(conf.get("thread_id") or "").strip()
        rid = str(state.get("run_id") or conf.get("run_id") or "").strip()
        if tid:
            from app.runtime.cancel_registry import is_cancelled

            if is_cancelled(tid, run_id=rid or None):
                logs = list(state.get("step_logs") or [])
                logs.append("reason : cancelled by user")
                patch = on_cancelled(reason="user cancelled")
                return {**patch, "step_logs": logs}

        step = int(state.get("step", 0)) + 1
        max_steps = int(state.get("max_steps", 10))
        logs: list[str] = list(state.get("step_logs") or [])

        if step > max_steps:
            ending = on_budget_exceeded(step=step, max_steps=max_steps)
            logs.append(f"step{step} : {ending['end_reason']}")
            return {
                "step": step,
                "status": ending["status"],
                "end_reason": ending["end_reason"],
                "step_logs": logs,
                "messages": [AIMessage(content=ending["end_reason"])],
            }

        # 会话门面先滤表面（已提交 ∪ 本轮），再交给近窗/摘要
        session = SessionMemory.from_state(state)
        history = session.surface_messages(
            current_run_id=str(state.get("run_id") or ""),
        )
        settings = get_settings()
        ctx = build_model_context(
            history,
            max_turns=int(settings.context_max_turns),
            summary_enabled=bool(settings.context_summary_enabled),
            summary_mode=str(settings.context_summary_mode or "hybrid"),
            pointer_max=int(settings.context_pointer_max),
            llm_batch_size=int(settings.context_summary_llm_batch),
            rolling_summary=str(state.get("rolling_summary") or ""),
            summary_through_turn=int(state.get("summary_through_turn", -1)),
            summary_pending_rules=str(state.get("summary_pending_rules") or ""),
            summary_pending_turn_count=int(
                state.get("summary_pending_turn_count") or 0
            ),
            # 摘要压缩用未 bind_tools 的原模型，避免工具 schema 干扰
            llm=model,
            # 已由 SessionMemory 过滤，避免二次过滤
            suppressed_run_ids=None,
            committed_run_ids=None,
            current_run_id="",
        )
        summary_state = {
            "rolling_summary": ctx.rolling_summary,
            "summary_through_turn": ctx.summary_through_turn,
            "summary_pending_rules": ctx.summary_pending_rules,
            "summary_pending_turn_count": ctx.summary_pending_turn_count,
        }
        # 硬进度 Plan 块拼进 HumanMessage；会话记忆在 ctx.messages，两路分工
        plan_ctx = format_plan_context(
            plan=list(state.get("plan") or []),
            plan_skipped=bool(state.get("plan_skipped", True)),
            plan_step_index=int(state.get("plan_step_index") or 0),
            plan_status=list(state.get("plan_status") or []) or None,
        )
        # 验证环 / 任务门禁失败回喂：让重试不盲跑
        eval_block = ""
        last_eval = state.get("last_eval") or {}
        if isinstance(last_eval, dict) and last_eval.get("passed") is False:
            eval_block = (
                f"[eval_failed] step={last_eval.get('step_index')} "
                f"rule={last_eval.get('rule')} "
                f"retry={state.get('step_retry_count', 0)} "
                f"reason={last_eval.get('reason')}"
            )
        task_block = ""
        last_tv = state.get("last_task_verify") or {}
        if isinstance(last_tv, dict) and last_tv.get("passed") is False:
            task_block = (
                f"[verify_task_failed] reason={last_tv.get('reason')} "
                f"checks={last_tv.get('checks')}"
            )
        # C3 极薄：仅当近窗已有 cred 标记时加一句用法（分策在 tools 后处理）
        cred_hint = format_cred_usage_hint(ctx.messages)
        # ERR-1：工具契约失败结构化回喂（历史里已有 ToolMessage；此处只加短块）
        tool_fail_block = format_tool_failed_block(
            list(state.get("last_tool_errors") or [])
        )
        workspace_fact = format_workspace_fact_line(settings=settings)
        long_mem_block = format_long_mem_reason_block(settings=settings)
        chunks = [
            c
            for c in (
                plan_ctx,
                workspace_fact,
                long_mem_block,
                eval_block,
                task_block,
                tool_fail_block,
                cred_hint,
                NEXT_STEP_PROMPT,
            )
            if c
        ]
        next_prompt = "\n\n".join(chunks)
        invoke_messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            *ctx.messages,
            HumanMessage(content=next_prompt),
        ]
        # TOK-1：进模硬上限（budget<=0 关闭）；只裁本轮副本
        trim = trim_messages_to_budget(
            invoke_messages,
            int(settings.context_token_budget),
            chars_per_token=float(settings.context_chars_per_token),
        )
        invoke_messages = list(trim.messages)
        if trim.trimmed:
            logs.append(
                f"step{step} : context_trimmed "
                f"~{trim.tokens_before}->{trim.tokens_after}/{trim.budget}"
            )
        if bool(settings.context_dump_projection):
            dump_projected_messages(
                invoke_messages,
                step=step,
                extra={
                    "summary_through_turn": ctx.summary_through_turn,
                    "pending_turn_count": ctx.summary_pending_turn_count,
                    "pointer_count": len(ctx.pointers),
                    "token_budget": trim.budget,
                    "tokens_after": trim.tokens_after,
                    "context_trimmed": trim.trimmed,
                },
            )
        ai: AIMessage = llm_with_tools.invoke(invoke_messages)

        tool_calls = ai.tool_calls or []
        thought = (ai.content or "").strip()
        if tool_calls:
            names = ", ".join(tc.get("name", "?") for tc in tool_calls)
            logs.append(f"step{step} : think={thought or '(tool-only)'} tools=[{names}]")
            return {
                "messages": [ai],
                "step": step,
                "status": "running",
                "step_logs": logs,
                **summary_state,
            }

        ending = on_text_only_finish(thought=thought)
        logs.append(f"step{step} : think={thought or '(empty)'} tools=[] → {ending['status']}")
        return {
            "messages": [ai],
            "step": step,
            "status": ending["status"],
            "end_reason": ending["end_reason"],
            "step_logs": logs,
            **summary_state,
        }

    return reason


def make_tools_node(tools: list, model: BaseChatModel | None = None):
    """
    工厂：生成 tools 节点。

    内部用 LangGraph 预置 ToolNode 执行 tool_calls；
    若 ``TOOL_BATCH_PATH_AWARE`` 开启，则先按路径冲突切批：批间顺序、批内仍可并行。
    仅当执行到 terminate 时写入 completed/abandoned（随后 summarize）。
    普通工具失败不在此结束。
    本轮工具结束后：在节点内做业务评价（验证环）；通过才推进，失败累加重试。
    ``model`` 供 V8 ``llm_judge``（开关关闭时不调用）。
    """
    base = ToolNode(tools)

    def tools_node(state: dict, config: Optional[RunnableConfig] = None) -> dict:
        settings = get_settings()
        if bool(getattr(settings, "tool_batch_path_aware", True)):
            result = invoke_tool_node_path_aware(
                base,
                state,
                root=get_workspace_root(settings),
                config=config,
            )
        else:
            result = base.invoke(state, config) if config is not None else base.invoke(state)
        batch_sizes = result.pop("_tool_batch_sizes", None)
        messages = result.get("messages") or []
        logs: list[str] = list(state.get("step_logs") or [])
        step = int(state.get("step", 0))
        if batch_sizes:
            logs.append(
                f"step{step} : tool_batches={len(batch_sizes)} sizes={batch_sizes}"
            )

        # 收集本轮 ToolMessage；瞬时失败可在本节点内重跑（V6b）
        tool_msgs: list[ToolMessage] = [
            m for m in messages if isinstance(m, ToolMessage)
        ]
        if bool(settings.plan_tool_transient_retry_enabled):
            tool_msgs, retry_logs = retry_transient_tool_messages(
                prior_messages=list(state.get("messages") or []),
                tool_messages=tool_msgs,
                tools=tools,
                max_retries=int(settings.plan_tool_transient_max_retries),
            )
            logs.extend(retry_logs)
            # 用重试后的结果替换返回的 ToolMessage（顺序与原先一致）
            rebuilt: list = []
            ti = 0
            for m in messages:
                if isinstance(m, ToolMessage):
                    rebuilt.append(tool_msgs[ti])
                    ti += 1
                else:
                    rebuilt.append(m)
            messages = rebuilt

        # CRED-SCORE：统一评估入口（tools 后处理；reason 不背分策）
        cred_patch: list = []
        if bool(settings.cred_score_enabled):
            messages, cred_patch = apply_cred_to_tool_messages(
                messages,
                settings=settings,
            )
            tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]

        # ERR-1：瞬时重试之后，整理本轮工具契约失败（本轮覆盖 last_tool_errors）
        fail_records: list = []
        if bool(getattr(settings, "tool_failure_feedback_enabled", True)):
            fail_records = build_tool_failure_records(tool_msgs)

        updates: dict = {"messages": messages, "step_logs": logs, "status": "running"}
        if cred_patch:
            prev_creds = list(state.get("evidence_creds") or [])
            updates["evidence_creds"] = prev_creds + cred_patch
        # 每轮覆盖：有失败则写入，无失败则清空，避免陈旧摘要误导 reason
        updates["last_tool_errors"] = list(fail_records)

        # 优先从本轮 AI 的 terminate 参数取 outcome（比解析返回串更稳）
        terminate_args = _last_terminate_args(state.get("messages") or [])

        # Explore：把工具返回的报告写入 state，供 SSE / 后续节点读取
        for msg in tool_msgs:
            if msg.name == "explore_codebase":
                report_dict = parse_explore_report_from_tool_content(str(msg.content))
                if report_dict is None:
                    cached = get_last_explore_report()
                    report_dict = cached.to_dict() if cached else None
                if report_dict is not None:
                    updates["explore_last_report"] = report_dict
                    logs.append(
                        "step{0} : explore summary={1}".format(
                            step,
                            str(report_dict.get("summary") or "")[:120],
                        )
                    )

        for msg in tool_msgs:
            logs.append(f"step{step} : tool={msg.name} result={msg.content}")
            if msg.name != "terminate" and not str(msg.content).startswith("terminated:"):
                continue

            outcome = "success"
            reason = "task completed"
            if terminate_args:
                outcome = str(terminate_args.get("outcome") or "success")
                reason = str(terminate_args.get("reason") or reason)
            else:
                parsed = parse_terminate_from_tool_content(str(msg.content))
                if parsed:
                    outcome, reason = parsed

            ending = on_terminate(outcome=outcome, reason=reason)
            updates["status"] = ending["status"]
            updates["end_reason"] = ending["end_reason"]
            break

        # 验证环：评价挂在 tools 内（非独立图节点）；逻辑失败才累加 step_retry
        plan_patch = update_plan_after_tools_with_eval(
            state,
            tool_msgs,
            max_retries=int(settings.plan_step_max_retries),
            advance_mode=str(settings.plan_advance_mode or "eval_pass"),
            light_read_gate=bool(settings.plan_eval_light_read),
            llm=model,
            llm_judge_enabled=bool(settings.plan_eval_llm_judge_enabled),
        )
        if plan_patch:
            updates.update(plan_patch)
            idx = plan_patch.get("plan_step_index")
            n = len(plan_patch.get("plan") or [])
            ev = plan_patch.get("last_eval") or {}
            logs.append(
                f"step{step} : plan_progress index={idx}/{n} "
                f"eval_passed={ev.get('passed')} retry={plan_patch.get('step_retry_count')}"
            )

        # HITL-DYN D4：连续人拒计数；达阈值标 failed→replan，用尽则 abandoned
        hitl_patch = apply_hitl_reject_recovery(
            {**state, **updates},
            tool_msgs,
            settings=settings,
        )
        if hitl_patch:
            already_terminal = str(updates.get("status") or "") in TERMINAL
            if already_terminal:
                hitl_patch.pop("status", None)
                hitl_patch.pop("end_reason", None)
            updates.update(hitl_patch)
            logs.append(
                f"step{step} : hitl_reject_count={hitl_patch.get('hitl_reject_count')} "
                f"blockers={str(hitl_patch.get('plan_blockers') or '')[:80]}"
            )

        updates["step_logs"] = logs
        return updates

    return tools_node


def make_query_rewrite_node(model: BaseChatModel):
    """
    入口提问整理节点：归一化 + 规则/LLM；写入有效任务文本供后续 plan_clf/plan。

    开关关闭时直通原文，不调用整理逻辑中的 LLM 路径。
    """
    llm = model

    def query_rewrite_node(state: dict) -> dict:
        """执行 QUERY-REWRITE 并追加 step_logs。"""
        logs: list[str] = list(state.get("step_logs") or [])
        settings = get_settings()
        user_q = first_user_text(state.get("messages") or [])

        if not bool(getattr(settings, "query_rewrite_enabled", True)):
            logs.append("query_rewrite : disabled passthrough")
            return {
                "query_rewrite_text": user_q,
                "query_rewrite_need_clarify": False,
                "query_rewrite_clarify_question": "",
                "query_rewrite_source": "disabled",
                "query_rewrite_reason": "disabled",
                "query_rewrite_confidence": "high",
                "step_logs": logs,
                "status": "running",
            }

        result = rewrite_query(user_q, model=llm)
        clarify_q = result.clarify_question or ""
        logs.append(
            f"query_rewrite : source={result.source} conf={result.confidence} "
            f"clarify={result.need_clarify} reason={result.reason}"
        )
        return {
            "query_rewrite_text": result.rewritten_text,
            "query_rewrite_need_clarify": result.need_clarify,
            "query_rewrite_clarify_question": clarify_q,
            "query_rewrite_source": result.source,
            "query_rewrite_reason": result.reason,
            "query_rewrite_confidence": result.confidence,
            "step_logs": logs,
            "status": "running",
        }

    return query_rewrite_node


def make_plan_node(model: BaseChatModel):
    """
    plan 节点：不绑工具；产出步骤清单并初始化硬进度字段。

    仅在 route_need_plan 判定为需要规划时进入本节点。
    """
    llm = model

    def plan_node(state: dict) -> dict:
        logs: list[str] = list(state.get("step_logs") or [])
        user_q = effective_user_task(state)
        prompt = [
            SystemMessage(content=PLAN_PROMPT),
            HumanMessage(content=f"User task:\n{user_q}\n\nReturn JSON plan now."),
        ]
        ai: AIMessage = llm.invoke(prompt)
        raw = (ai.content or "").strip()
        steps = parse_plan_output(raw)
        plan_obj = Plan.from_steps(steps) if steps else Plan.empty_skipped()
        logs.append(
            f"plan : steps={len(steps)} preview={steps[:3]!r}"
            f"{'…' if len(steps) > 3 else ''}"
        )
        return {
            **plan_obj.to_state_updates(),
            "step_retry_count": 0,
            "last_eval": {},
            "plan_acceptance": [],
            "step_logs": logs,
            "messages": [AIMessage(content=f"[plan]\n{raw}" if raw else "[plan]\n(empty)")],
            "status": "running",
        }

    return plan_node


def make_replan_node(model: BaseChatModel):
    """
    replan 节点：不绑工具；根据旧清单与失败上下文生成新 steps 并换表。

    调用 ``Plan.replan_with_steps`` 提升 version / replan_count、重置 cursor。
    图路由挂接由后续步骤完成；本工厂可单独单测。
    """
    llm = model

    def replan_node(state: dict) -> dict:
        """执行一次重规划 LLM 调用并写回新计划字段。"""
        logs: list[str] = list(state.get("step_logs") or [])
        old = Plan.from_state(state)
        human = build_replan_human_message(state)
        prompt = [
            SystemMessage(content=REPLAN_PROMPT),
            HumanMessage(content=human),
        ]
        ai: AIMessage = llm.invoke(prompt)
        raw = (ai.content or "").strip()
        steps = parse_plan_output(raw)
        reason = (
            str(old.blockers or "").strip()
            or describe_failed_step(old)
            or "replan after failure"
        )
        new_plan = old.replan_with_steps(steps, reason=reason)
        logs.append(
            f"replan : v{old.version}->{new_plan.version} "
            f"count={new_plan.replan_count} steps={len(new_plan.steps)} "
            f"preview={list(new_plan.steps)[:3]!r}"
            f"{'…' if len(new_plan.steps) > 3 else ''}"
        )
        return {
            **new_plan.to_state_updates(),
            "step_retry_count": 0,
            "hitl_reject_count": 0,
            "last_eval": {},
            "plan_acceptance": [],
            "step_logs": logs,
            "messages": [
                AIMessage(
                    content=f"[replan]\n{raw}" if raw else "[replan]\n(empty)"
                )
            ],
            "status": "running",
        }

    return replan_node


def make_plan_clf_node(model: BaseChatModel):
    """
    入口分流节点：hybrid/rules/llm 判定是否需要显式 plan，写入 state 供路由与日志。
    """
    llm = model

    def plan_clf_node(state: dict) -> dict:
        """执行 PLAN-CLF 并追加 step_logs。"""
        logs: list[str] = list(state.get("step_logs") or [])
        settings = get_settings()
        user_q = effective_user_task(state)
        verdict = classify_plan_need(user_q, model=llm, settings=settings)
        logs.append(
            f"plan_clf : need={verdict.need_plan} conf={verdict.confidence} "
            f"source={verdict.source} reason={verdict.reason}"
        )
        return {
            "plan_clf_need": verdict.need_plan,
            "plan_clf_reason": verdict.reason,
            "plan_clf_source": verdict.source,
            "plan_clf_confidence": verdict.confidence,
            "step_logs": logs,
            "status": "running",
        }

    return plan_clf_node


def route_after_plan_clf(state: dict) -> str:
    """plan_clf 之后：需要规划 → plan，否则直接 reason。"""
    if bool(state.get("plan_clf_need")):
        return "plan"
    return "reason"


def route_need_plan(state: dict) -> str:
    """
    兼容旧测试名：等价于在无 plan_clf 节点时按 classify（model=None）分流。

    正式图请用 ``make_plan_clf_node`` + ``route_after_plan_clf``。
    """
    user_q = first_user_text(state.get("messages") or [])
    if classify_plan_need(user_q, model=None).need_plan:
        return "plan"
    return "reason"


def make_verify_task_node():
    """
    任务级收工门禁节点：summarize 之前调用 ``verify_task``。

    通过 → 去 summarize；失败 → 清终态并回 reason（由路由决定）。
    """

    def verify_task_node(state: dict) -> dict:
        """执行任务级核查并写回 last_task_verify。"""
        logs: list[str] = list(state.get("step_logs") or [])
        settings = get_settings()
        mode = str(settings.plan_verify_tests_mode or "auto").strip().lower()
        require_tests: bool | None
        if mode in {"always", "true", "1", "yes"}:
            require_tests = True
        elif mode in {"never", "false", "0", "no"}:
            require_tests = False
        else:
            require_tests = None

        result = verify_task(
            state,
            enabled=bool(settings.plan_verify_task_enabled),
            require_plan_done=bool(settings.plan_verify_require_plan_done),
            require_tests=require_tests,
        )
        logs.append(
            f"verify_task : passed={result.passed} reason={result.reason}"
        )
        patch: dict = {
            "step_logs": logs,
            "last_task_verify": result.as_dict(),
        }
        if result.passed:
            return patch

        # 挡收工：回到 running，让路由进 reason
        patch.update(
            {
                "status": "running",
                "end_reason": "",
                "plan_blockers": result.reason[:500],
                "messages": [
                    AIMessage(
                        content=f"[verify_task_failed]\n{result.reason}"
                    )
                ],
            }
        )
        return patch

    return verify_task_node


def route_after_verify_task(state: dict) -> str:
    """门禁通过 → summarize；失败 → reason；cancelled → 跳过总结直达落盘。"""
    if str(state.get("status") or "") == "cancelled":
        return "persist_run"
    tv = state.get("last_task_verify") or {}
    if isinstance(tv, dict) and tv.get("passed") is False:
        return "reason"
    return "summarize"


def make_summarize_node(model: BaseChatModel):
    """
    总结节点：不绑定工具，把执行过程收成给用户看的最终答复。

    SSE-TOK：优先 ``llm.stream`` + StreamWriter 推 token；失败则回退 ``invoke``。
    大厂常见做法：执行轨迹与「对用户可见答案」分离；
    总结只基于已发生的事实（尤其是 ToolMessage），避免编造。
    """
    llm = model

    def summarize(state: dict) -> dict:
        """跑总结 LLM，写入 final_answer；流式路径下边推 token。"""
        logs: list[str] = list(state.get("step_logs") or [])
        status = state.get("status") or "completed"
        end_reason = state.get("end_reason") or ""
        history = list(state.get("messages") or [])

        user_question = _first_user_question(history)
        tool_digest = _tool_results_digest(history)
        # 步骤日志也可能含大段 stdout；进模前再 trim，此处先截断防爆
        log_text = "\n".join(logs) if logs else "(no step logs)"
        if len(log_text) > 6000:
            log_text = log_text[:6000] + "\n…[step_logs truncated]"

        prompt = [
            SystemMessage(content=SUMMARIZE_PROMPT),
            HumanMessage(
                content=(
                    f"用户问题：\n{user_question}\n\n"
                    f"运行状态：{status}\n"
                    f"结束原因：{end_reason or '(无)'}\n\n"
                    f"工具结果摘要：\n{tool_digest}\n\n"
                    f"内部步骤日志（仅供参考，不要照抄格式）：\n{log_text}\n\n"
                    "请写出给用户的最终答复。"
                )
            ),
        ]
        # TOK-1-SUM：总结出口同样走进模硬帽（与 reason 共用预算配置）
        settings = get_settings()
        trim = trim_messages_to_budget(
            prompt,
            int(settings.context_token_budget),
            chars_per_token=float(settings.context_chars_per_token),
        )
        prompt = list(trim.messages)
        if trim.trimmed:
            logs.append(
                f"summarize : context_trimmed "
                f"~{trim.tokens_before}->{trim.tokens_after}/{trim.budget}"
            )
        final = ""
        try:
            final = _summarize_via_stream(llm, prompt)
        except Exception:  # noqa: BLE001 — 流式失败则整段 invoke
            ai: AIMessage = llm.invoke(prompt)
            final = _message_content_text(ai.content).strip()
        if not final:
            final = _fallback_answer(logs, tool_digest, status, end_reason)
        logs.append(f"summarize : {final[:200]}{'…' if len(final) > 200 else ''}")
        return {
            "final_answer": final,
            "step_logs": logs,
            "messages": [AIMessage(content=final)],
            "status": status if status in _TERMINAL_FOR_SUMMARIZE else "completed",
            "end_reason": end_reason,
        }

    return summarize


def make_persist_run_node(
    model: BaseChatModel | None = None,
    *,
    persist_event_log: bool = True,
):
    """
    结束落盘节点：flush 运行日志；正常晋升 ``committed_run_ids``，取消写 suppress。

    V3：正常结束时可选调用 LLM 更新 ``preferences.md``（取消跳过）。
    """

    def persist_run(state: dict, config: RunnableConfig) -> dict[str, Any]:
        """落盘运行日志；正常晋升 committed，取消写 suppress；可更新偏好。"""
        if state.get("persist_run_done"):
            return {}
        conf = (config or {}).get("configurable") or {}
        tid = str(conf.get("thread_id") or "").strip()
        rid = str(state.get("run_id") or conf.get("run_id") or "").strip()
        db_path = str(conf.get("checkpoint_path") or "").strip() or None
        user_prompt = first_user_text(state.get("messages") or []) or ""
        status = str(state.get("status") or "completed")
        final_answer = (state.get("final_answer") or "").strip()
        result = {
            "status": status,
            "end_reason": state.get("end_reason") or "",
            "step": state.get("step", 0),
            "step_logs": list(state.get("step_logs") or []),
            "messages": list(state.get("messages") or []),
            "final_answer": final_answer,
        }
        from app.context.long_mem import get_long_memory
        from app.context.memories import RunLogMemory
        from app.tasks.store import get_task_store

        store = get_task_store(get_settings(), path=db_path) if tid else None
        persisted = RunLogMemory(rid).flush_via_persist(
            thread_id=tid,
            user_prompt=user_prompt,
            result=result,
            task_store=store,
            run_id=rid,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=list(state.get("suppressed_run_ids") or []),
            existing_committed_run_ids=list(state.get("committed_run_ids") or []),
        )
        out: dict[str, Any] = {
            "persist_run_done": True,
            "run_id": rid or str(persisted.get("run_id") or state.get("run_id") or ""),
        }
        logs = list(state.get("step_logs") or [])
        # LONG-MEM V3：偏好更新（需模型；无模型则跳过）
        if model is not None and status != "cancelled":
            pref_out = get_long_memory().maybe_update_preferences(
                user_text=user_prompt,
                assistant_text=final_answer,
                model=model,
                status=status,
                settings=get_settings(),
            )
            if pref_out.written:
                logs.append(
                    f"long_mem_prefs : wrote={len(pref_out.preferences)} "
                    f"reason={pref_out.reason}"
                )
                out["step_logs"] = logs
                out["long_mem_prefs_written"] = True
            elif pref_out.attempted:
                logs.append(f"long_mem_prefs : skip reason={pref_out.reason}")
                out["step_logs"] = logs
        if status == "cancelled":
            out["suppressed_run_ids"] = list(persisted.get("suppressed_run_ids") or [])
        else:
            out["committed_run_ids"] = list(persisted.get("committed_run_ids") or [])
        return out

    return persist_run


def route_after_reason(state: dict) -> str:
    """reason 之后：cancelled → persist_run；有 tool_calls → tools；否则 → verify_task。"""
    if str(state.get("status") or "") == "cancelled":
        return "persist_run"
    if should_end(state):
        return "verify_task"
    messages = state.get("messages") or []
    if not messages:
        return "verify_task"
    last = messages[-1]
    if isinstance(last, AIMessage) and last.tool_calls:
        return "tools"
    return "verify_task"


def route_after_tools(state: dict) -> str:
    """
    tools 之后路由：

    - cancelled → persist_run（跳过 summarize）
    - 已终态（含 terminate / HITL 连拒用尽）→ verify_task（再 summarize）
    - 计划步 failed 且未达重规划上限 → replan（含 HITL 连拒升格）
    - 否则 → reason
    """
    if str(state.get("status") or "") == "cancelled":
        return "persist_run"
    if should_end(state):
        return "verify_task"
    settings = get_settings()
    if should_enter_replan(
        state, max_replans=int(settings.plan_max_replans)
    ):
        return "replan"
    return "reason"


def _last_terminate_args(messages: list) -> dict | None:
    for msg in reversed(messages):
        if not isinstance(msg, AIMessage):
            continue
        for tc in msg.tool_calls or []:
            if tc.get("name") == "terminate":
                args = tc.get("args") or {}
                return dict(args) if isinstance(args, dict) else {}
        break
    return None


def _first_user_question(messages: list) -> str:
    """从图 messages 取首条真实用户问题（跳过 reason 注入控制块）。"""
    for msg in messages:
        if isinstance(msg, HumanMessage):
            text = (msg.content or "").strip()
            if text and not is_reason_control_human(text):
                return text
    return "(未找到用户问题)"


def _tool_results_digest(messages: list, *, max_chars_per_tool: int = 800) -> str:
    """汇总 ToolMessage 供 summarize；单条过长则截断（防总结出口撑爆上下文）。"""
    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            body = _message_content_text(msg.content)
            if max_chars_per_tool > 0 and len(body) > max_chars_per_tool:
                body = body[:max_chars_per_tool] + "…[truncated]"
            lines.append(f"- {msg.name}: {body}")
    return "\n".join(lines) if lines else "(本轮未调用工具)"


def _fallback_answer(logs: list[str], tool_digest: str, status: str, end_reason: str) -> str:
    if status == "abandoned":
        return f"目前无法完成该任务。原因：{end_reason or '未说明'}。"
    if status == "budget_exceeded":
        base = f"已达到步数上限，任务未能完成。{end_reason}"
        if tool_digest and tool_digest != "(本轮未调用工具)":
            return f"{base}\n已有工具结果：\n{tool_digest}"
        return base
    if tool_digest and tool_digest != "(本轮未调用工具)":
        return f"任务状态：{status}\n根据工具结果：\n{tool_digest}"
    if logs:
        return "\n".join(logs[-3:])
    return f"已结束（status={status}），但没有可展示的结果。"
