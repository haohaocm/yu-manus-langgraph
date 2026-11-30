"""图节点与路由：reason（思考）/ tools（执行）/ summarize（总结）。"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.prebuilt import ToolNode

from app.config import get_settings
from app.context.dump import dump_projected_messages
from app.context.project import build_model_context
from app.graph.ending import (
    TERMINAL,
    on_budget_exceeded,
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
    first_user_text,
    format_plan_context,
    parse_plan_output,
    should_enter_replan,
)
from app.evaluation import update_plan_after_tools_with_eval, verify_task
from app.evaluation.transient_retry import retry_transient_tool_messages
from app.hitl.reject_recovery import apply_hitl_reject_recovery
from app.prompts import (
    NEXT_STEP_PROMPT,
    PLAN_PROMPT,
    REPLAN_PROMPT,
    SUMMARIZE_PROMPT,
    SYSTEM_PROMPT,
)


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

    def reason(state: dict) -> dict:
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

        history = list(state.get("messages") or [])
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
        chunks = [
            c for c in (plan_ctx, eval_block, task_block, NEXT_STEP_PROMPT) if c
        ]
        next_prompt = "\n\n".join(chunks)
        invoke_messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            *ctx.messages,
            HumanMessage(content=next_prompt),
        ]
        if bool(settings.context_dump_projection):
            dump_projected_messages(
                invoke_messages,
                step=step,
                extra={
                    "summary_through_turn": ctx.summary_through_turn,
                    "pending_turn_count": ctx.summary_pending_turn_count,
                    "pointer_count": len(ctx.pointers),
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
    仅当执行到 terminate 时写入 completed/abandoned（随后 summarize）。
    普通工具失败不在此结束。
    本轮工具结束后：在节点内做业务评价（验证环）；通过才推进，失败累加重试。
    ``model`` 供 V8 ``llm_judge``（开关关闭时不调用）。
    """
    base = ToolNode(tools)

    def tools_node(state: dict) -> dict:
        result = base.invoke(state)
        messages = result.get("messages") or []
        logs: list[str] = list(state.get("step_logs") or [])
        step = int(state.get("step", 0))
        settings = get_settings()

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

        updates: dict = {"messages": messages, "step_logs": logs, "status": "running"}

        # 优先从本轮 AI 的 terminate 参数取 outcome（比解析返回串更稳）
        terminate_args = _last_terminate_args(state.get("messages") or [])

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


def make_plan_node(model: BaseChatModel):
    """
    plan 节点：不绑工具；产出步骤清单并初始化硬进度字段。

    仅在 route_need_plan 判定为需要规划时进入本节点。
    """
    llm = model

    def plan_node(state: dict) -> dict:
        logs: list[str] = list(state.get("step_logs") or [])
        user_q = first_user_text(state.get("messages") or [])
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
        user_q = first_user_text(state.get("messages") or [])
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
    """门禁通过（或未写失败）→ summarize；否则 → reason。"""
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
        log_text = "\n".join(logs) if logs else "(no step logs)"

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


def route_after_reason(state: dict) -> str:
    """reason 之后：有 tool_calls → tools；否则 → verify_task（再 summarize）。"""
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

    - 已终态（含 terminate / HITL 连拒用尽）→ verify_task（再 summarize）
    - 计划步 failed 且未达重规划上限 → replan（含 HITL 连拒升格）
    - 否则 → reason
    """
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
    for msg in messages:
        if isinstance(msg, HumanMessage):
            text = (msg.content or "").strip()
            if text and text != NEXT_STEP_PROMPT:
                return text
    return "(未找到用户问题)"


def _tool_results_digest(messages: list) -> str:
    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            lines.append(f"- {msg.name}: {msg.content}")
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
