"""Manus 运行门面：组装模型 / 工具 / 图，并返回统一结果字典；CA-5 提供事件流。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.config import get_settings
from app.evaluation.verify_task import resolve_verification_state
from app.graph.build import build_manus_graph
from app.graph.checkpointing import (
    get_sqlite_checkpointer,
    get_thread_history,
    get_thread_state,
    new_thread_id,
    resolve_checkpoint_path,
    thread_config,
    thread_has_state,
)
from app.graph.ending import on_cancelled
from app.llm import build_chat_model
from app.routing.context import RouteContext, use_route
from app.routing.difficulty import classify_difficulty
from app.routing.invoker import TierInvoker
from app.routing.tiers import parse_difficulty
from app.context.events import append_run_event, mirror_step_logs
from app.runtime.cancel_registry import is_cancelled
from app.context.long_mem import get_long_memory
from app.context.long_mem.store import RememberRulesOutcome
from app.context.memories import RunLogMemory, SessionMemory
from app.multimodal.contracts import (
    AttachmentMetadataRegistry,
    get_attachment_registry,
    normalize_multimodal_input,
)
from app.runtime.ingress import (
    normalize_client_thread_id,
    prepare_hitl_resume,
    prepare_ingress,
)
from app.tasks.store import get_task_store
from app.tools.loader import load_agent_tools


def _remember_rules_graph_result(
    outcome: RememberRulesOutcome,
    *,
    user_prompt: str,
) -> dict[str, Any]:
    """把规则快路径结果收成与图终态相近的 dict，供落盘与 API 返回。"""
    wrote_n = len(outcome.rules) if outcome.written else 0
    return {
        "final_answer": outcome.message,
        "status": "completed",
        "end_reason": "long_mem_rules_early_exit",
        "step": 0,
        "step_logs": [
            f"long_mem_rules : written={outcome.written} wrote={wrote_n} "
            f"early_exit=1 reason={outcome.reason}"
        ],
        "messages": [
            HumanMessage(content=user_prompt),
            AIMessage(content=outcome.message),
        ],
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "plan_status": [],
        "plan_version": 0,
        "replan_count": 0,
        "plan_blockers": "",
        "long_mem_rules_written": bool(outcome.written),
        "long_mem_rules_reason": outcome.reason,
    }


def _rules_fastpath_should_early_exit(outcome: RememberRulesOutcome) -> bool:
    """仅记规则（含已存在去重）时允许跳过主图。"""
    return bool(
        outcome.early_exit
        and outcome.triggered
        and outcome.reason in ("written", "all_duplicates")
    )


def _long_mem_rules_log_line(outcome: RememberRulesOutcome) -> str:
    """可观测：写入/去重结果写进 step_logs。"""
    n = len(outcome.rules) if outcome.written else 0
    return (
        f"long_mem_rules : written={outcome.written} wrote={n} "
        f"early_exit={int(bool(outcome.early_exit))} reason={outcome.reason}"
    )


def _long_mem_rules_event(
    outcome: RememberRulesOutcome,
    *,
    thread_id: str,
    run_id: str,
) -> dict[str, Any]:
    """SSE：中途/开跑规则快路径可观测事件。"""
    return {
        "type": "long_mem_rules",
        "written": bool(outcome.written),
        "early_exit": bool(outcome.early_exit),
        "reason": outcome.reason,
        "rules": list(outcome.rules),
        "message": outcome.message,
        "thread_id": thread_id,
        "task_id": thread_id,
        "run_id": run_id,
    }


def _event_snapshot_only(
    *,
    user_prompt: str,
    result: dict[str, Any],
    run_id: str = "",
) -> list[dict[str, Any]]:
    """
    仅组装 event log 快照供 API 返回，不落盘。

    成功路径落盘已由图内 ``persist_run`` 完成时使用，避免双写。
    """
    from app.context.events import build_event_log_from_result

    rid = (run_id or "").strip() or None
    log = build_event_log_from_result(
        user_prompt=user_prompt, result=result, run_id=rid
    )
    return log.snapshot()


def _extract_interrupt_payload(chunk: dict[str, Any]) -> dict[str, Any] | None:
    """
    从 stream updates 里取出 HITL 提案。

    LangGraph 在挂起时会发 ``{'__interrupt__': (Interrupt(value=提案), ...)}``。
    """
    if "__interrupt__" not in chunk:
        return None
    inter = chunk["__interrupt__"]
    items = inter if isinstance(inter, (list, tuple)) else (inter,)
    for item in items:
        val = getattr(item, "value", item)
        if isinstance(val, dict):
            return val
    return {"raw": str(inter)}


def _consume_graph_stream(
    stream_iter: Any,
    *,
    tid: str,
    last_values: dict[str, Any],
    run_id: str = "",
) -> Iterator[dict[str, Any]]:
    """
    消费 graph.stream 的 updates/custom，产出 SSE 事件；遇 HITL 则 yield hitl_required 后结束。

    每一轮迭代前按本轮 run_id（无则回退 thread）查询取消旗标；
    已取消则 yield ``type=cancelled`` 并返回（协作停止）。
    """
    rid = (run_id or "").strip()

    def _cancel_event() -> dict[str, Any]:
        """构造 cancelled 事件（带 thread / run 身份）。"""
        ev: dict[str, Any] = {"type": "cancelled", "thread_id": tid, "task_id": tid}
        if rid:
            ev["run_id"] = rid
        return ev

    for mode, chunk in stream_iter:
        if is_cancelled(tid, run_id=rid or None):
            yield _cancel_event()
            return
        if mode == "custom":
            if isinstance(chunk, dict) and chunk.get("type") == "token":
                tok: dict[str, Any] = {
                    "type": "token",
                    "node": chunk.get("node") or "summarize",
                    "delta": chunk.get("delta") or "",
                    "thread_id": tid,
                    "task_id": tid,
                }
                if rid:
                    tok["run_id"] = rid
                yield tok
            continue
        if mode != "updates" or not isinstance(chunk, dict):
            continue
        payload = _extract_interrupt_payload(chunk)
        if payload is not None:
            yield {
                "type": "hitl_required",
                "thread_id": tid,
                "task_id": tid,
                "proposal": payload,
                # 扁平字段方便前端少一层取值
                "tool": payload.get("tool"),
                "path": payload.get("path"),
                "command": payload.get("command"),
                "diff_text": payload.get("diff_text"),
                "preview_text": payload.get("preview_text"),
                "mcp_target": payload.get("mcp_target"),
                "mcp_args_preview": payload.get("mcp_args_preview"),
                "risk": (payload.get("verdict") or {}).get("risk")
                if isinstance(payload.get("verdict"), dict)
                else payload.get("risk"),
                **({"run_id": rid} if rid else {}),
            }
            return
        for node_name, update in chunk.items():
            if node_name == "__interrupt__":
                continue
            if not isinstance(update, dict):
                continue
            last_values.update(update)
            # P4：过程中把新增 step_logs / 节点名写入 EventLog 缓冲
            if rid:
                mirror_step_logs(rid, last_values.get("step_logs"))
                append_run_event(rid, "node", node=str(node_name))
            yield {
                "type": "node",
                **_summarize_node_update(str(node_name), update),
            }
            if is_cancelled(tid, run_id=rid or None):
                yield _cancel_event()
                return


def _finish_cancelled_run(
    *,
    tid: str,
    last_values: dict[str, Any],
    user_prompt: str,
    persist_event_log: bool,
    task_store: Any,
    run_id: str = "",
    graph: Any | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    用户取消后的收尾：中断 outcome 落盘 + 登记 suppress，返回 done 事件。

    与图内 ``persist_run`` 共用 ``persist_run_artifacts``；跳过 summarize 长总结。
    有 checkpointer 时 ``update_state`` 写回 cancelled / suppressed / persist_run_done。
    """
    patch = on_cancelled(reason="user cancelled")
    last_values.update(patch)
    ver = resolve_verification_state(
        last_values,
        status="cancelled",
        end_reason=patch.get("end_reason") or "user cancelled",
    )
    last_values["verification"] = ver.verification
    last_values["verification_reason"] = ver.reason
    logs: list[str] = list(last_values.get("step_logs") or [])
    # 轻量保留已发生步骤痕迹，便于 UI；不是完整 summarize 节点
    final = "\n".join(logs[-5:]) if logs else ""
    result_for_log = {
        "status": "cancelled",
        "end_reason": patch.get("end_reason") or "user cancelled",
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "step": last_values.get("step", 0),
        "step_logs": logs,
        "messages": last_values.get("messages") or [],
        "final_answer": final,
    }
    # 运行日志 flush；persist 内经 SessionMemory.suppress，不晋升
    persisted = RunLogMemory(run_id).flush_via_persist(
        thread_id=tid,
        user_prompt=user_prompt,
        result=result_for_log,
        task_store=task_store,
        run_id=run_id,
        persist_event_log=persist_event_log,
        existing_suppressed_run_ids=list(
            last_values.get("suppressed_run_ids") or []
        ),
        existing_committed_run_ids=list(
            last_values.get("committed_run_ids") or []
        ),
    )
    rid = str(persisted.get("run_id") or run_id or "")
    suppressed = list(persisted.get("suppressed_run_ids") or [])
    if rid and rid not in suppressed:
        suppressed = (
            SessionMemory(suppressed_run_ids=suppressed)
            .suppress(rid)
            .as_state_patch()["suppressed_run_ids"]
        )
    last_values["suppressed_run_ids"] = suppressed
    last_values["persist_run_done"] = True
    last_values["final_answer"] = final
    state_patch = {
        **patch,
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "final_answer": final,
        "suppressed_run_ids": suppressed,
        "persist_run_done": True,
        "run_id": rid,
    }
    if graph is not None and config is not None:
        try:
            graph.update_state(config, state_patch)
        except Exception:  # noqa: BLE001 — 无 checkpoint / 图已结束时忽略
            pass
    return {
        "type": "done",
        "thread_id": tid,
        "task_id": tid,
        "status": "cancelled",
        "end_reason": patch.get("end_reason") or "user cancelled",
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "steps": last_values.get("step", 0),
        "answer": final,
        "final_answer": final,
        "plan": list(last_values.get("plan") or []),
        "run_id": rid,
        "cancelled": True,
        "suppressed_run_ids": suppressed,
    }


def _fresh_input(user_prompt: str, max_steps: int) -> dict:
    """构造新 thread 的初始图输入（委托图外 ingress，保持旧调用兼容）。"""
    from app.runtime.ingress import build_fresh_invoke_input

    return build_fresh_invoke_input(user_prompt, max_steps)


def _preview_text(value: Any, *, limit: int = 240) -> str:
    """把任意对象压成短预览字符串，便于 SSE 推送。"""
    text = "" if value is None else str(value)
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _summarize_node_update(node: str, update: dict[str, Any]) -> dict[str, Any]:
    """把节点 state 增量收成前端可读的小字典（不含完整 messages）。"""
    out: dict[str, Any] = {"node": node}
    if "status" in update:
        out["status"] = update.get("status")
    if "step" in update:
        out["step"] = update.get("step")
    if "end_reason" in update:
        out["end_reason"] = _preview_text(update.get("end_reason"), limit=120)
    if "verification" in update and update.get("verification"):
        out["verification"] = str(update.get("verification"))
    if "verification_reason" in update and update.get("verification_reason"):
        out["verification_reason"] = _preview_text(
            update.get("verification_reason"), limit=160
        )
    if "final_answer" in update and update.get("final_answer"):
        # summarize 正文已由 token 事件推送；此处只留短预览，避免与 answer 三重重复
        limit = 120 if node == "summarize" else 400
        out["final_answer"] = _preview_text(update.get("final_answer"), limit=limit)
    if "plan" in update:
        plan = list(update.get("plan") or [])
        out["plan"] = plan
        out["plan_skipped"] = update.get("plan_skipped")
    if "query_rewrite_text" in update or "query_rewrite_source" in update:
        out["query_rewrite_text"] = _preview_text(
            update.get("query_rewrite_text"), limit=200
        )
        out["query_rewrite_need_clarify"] = update.get("query_rewrite_need_clarify")
        out["query_rewrite_clarify_question"] = _preview_text(
            update.get("query_rewrite_clarify_question"), limit=160
        )
        out["query_rewrite_source"] = update.get("query_rewrite_source")
        out["query_rewrite_reason"] = _preview_text(
            update.get("query_rewrite_reason"), limit=160
        )
        out["query_rewrite_confidence"] = update.get("query_rewrite_confidence")
    if "plan_clf_need" in update:
        out["plan_clf_need"] = update.get("plan_clf_need")
        out["plan_clf_reason"] = _preview_text(update.get("plan_clf_reason"), limit=160)
        out["plan_clf_source"] = update.get("plan_clf_source")
        out["plan_clf_confidence"] = update.get("plan_clf_confidence")
    if "task_type" in update:
        out["task_type"] = update.get("task_type")
        out["task_type_reason"] = _preview_text(update.get("task_type_reason"), limit=160)
        out["task_type_source"] = update.get("task_type_source")
    if "explore_last_report" in update and update.get("explore_last_report"):
        rep = update.get("explore_last_report") or {}
        if isinstance(rep, dict):
            out["explore_summary"] = _preview_text(rep.get("summary"), limit=240)
            paths = rep.get("paths") or []
            if isinstance(paths, list):
                out["explore_paths"] = [str(p) for p in paths[:8]]
            unc = rep.get("uncertainties") or []
            if isinstance(unc, list) and unc:
                out["explore_uncertainties"] = _preview_text(
                    "; ".join(str(u) for u in unc[:5]), limit=160
                )
    logs = list(update.get("step_logs") or [])
    if logs and node != "summarize":
        out["log_tail"] = _preview_text(logs[-1], limit=300)
    # summarize：不重复刷 think/log（token 已承担正文）
    if node == "summarize":
        return out
    # 最近一条 AI / Tool 预览
    for msg in reversed(list(update.get("messages") or [])):
        if isinstance(msg, ToolMessage):
            out["tool"] = msg.name
            out["tool_preview"] = _preview_text(msg.content, limit=200)
            break
        if isinstance(msg, AIMessage):
            if msg.tool_calls:
                out["tool_calls"] = [
                    (tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None))
                    for tc in msg.tool_calls
                ]
            if msg.content:
                out["think_preview"] = _preview_text(msg.content, limit=200)
            break
    return out


def _resolve_route(
    settings: Any,
    model: BaseChatModel | None,
    difficulty: str | None,
    route_invoker: TierInvoker | None,
    user_prompt: str = "",
) -> RouteContext | None:
    """
    MULTI-AGENT-ROUTE + DIFF-CLF：决定本次运行是否走多模型路由，返回路由上下文或 ``None``（旧逻辑）。

    - 显式传了 ``model``：调用方指定单一模型，优先级最高，不路由；
    - 开关 ``llm_routing_enabled`` 为真、或显式传 ``difficulty`` / ``route_invoker``：开启路由；
    - 显式传了 ``difficulty``：直接解析（``source="explicit"``），写错抛 ``ValueError``；
    - 未传 ``difficulty``：调用 ``classify_difficulty(user_prompt)`` 按规则打分（``source="rules"``）；
      未命中任何规则时退回配置 ``llm_default_tier``（``source="default"``）。
    """
    if model is not None:
        return None
    if not (settings.llm_routing_enabled or difficulty or route_invoker is not None):
        return None
    invoker = route_invoker or TierInvoker(settings)
    if difficulty:
        tier = parse_difficulty(difficulty)
        return RouteContext(
            invoker=invoker,
            task_tier=tier,
            route_reason=(f"显式指定:{difficulty}",),
            route_source="explicit",
        )
    verdict = classify_difficulty(user_prompt)
    tier = verdict.tier if verdict.source == "rules" else parse_difficulty(settings.llm_default_tier)
    return RouteContext(
        invoker=invoker,
        task_tier=tier,
        route_reason=tuple(verdict.reasons),
        route_source=verdict.source,
    )


def _route_result_fields(route: RouteContext | None) -> dict[str, Any]:
    """运行结果附加的路由字段：任务档位、判定理由/来源、每次调用记录、按档位汇总（未路由时为空）。"""
    if route is None:
        return {
            "route_tier": "",
            "route_reason": [],
            "route_source": "",
            "call_records": [],
            "call_stats": {},
        }
    return {
        "route_tier": route.task_tier,
        "route_reason": list(route.route_reason),
        "route_source": route.route_source,
        "call_records": [r.to_dict() for r in route.invoker.records],
        "call_stats": route.invoker.summary(),
    }


def _iter_with_route(route: RouteContext | None, iterable: Iterable[Any]) -> Iterator[Any]:
    """
    ROUTE-SSE：逐步推进 ``iterable``，每次取下一项时临时设置路由上下文、取完即还原。

    流式生成器每次 ``next`` 可能跑在不同线程 / 上下文（如 Starlette 线程池），
    不能用一个 ``with use_route`` 包住整个生成器，否则上下文丢失或还原时报错。
    """
    it = iter(iterable)
    while True:
        with use_route(route):
            try:
                item = next(it)
            except StopIteration:
                return
        yield item


def _route_start_fields(route: RouteContext | None) -> dict[str, Any]:
    """SSE ``start`` 事件附带的路由判定字段（未开路由时为空值）。"""
    if route is None:
        return {"route_tier": "", "route_source": "", "route_reason": []}
    return {
        "route_tier": route.task_tier,
        "route_source": route.route_source,
        "route_reason": list(route.route_reason),
    }


def _saved_route_tier(checkpointer: Any, thread_id: str) -> str:
    """ROUTE-SSE T1：从 checkpoint 读出首跑记下的 ``route_tier``；读不到（无快照 / 单一模式）返回空串。"""
    try:
        tup = checkpointer.get_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    except Exception:  # noqa: BLE001 — 读不到快照就按单一模式续跑
        return ""
    if tup is None:
        return ""
    values = (tup.checkpoint or {}).get("channel_values") or {}
    return str(values.get("route_tier") or "").strip()


def _resolve_resume_route(
    settings: Any,
    model: BaseChatModel | None,
    difficulty: str | None,
    saved_tier: str,
    route_invoker: TierInvoker | None,
) -> RouteContext | None:
    """
    ROUTE-SSE T1：决定 HITL 续跑用单一模型还是沿用路由。

    - 显式传了 ``model``：单一模型（同首跑规则）；
    - 显式传了 ``difficulty``：以传入档位为准（``source="explicit"``，写错抛 ``ValueError``）；
    - 否则 checkpoint 里有首跑档位：沿用该档位（``source="checkpoint"``）；
    - 都没有：首跑本来就是单一模式，续跑也用单一模型（不重新判难度，续跑拿不到题目原文）。
    """
    if model is not None:
        return None
    if difficulty:
        return _resolve_route(settings, None, difficulty, route_invoker)
    if not saved_tier:
        return None
    return RouteContext(
        invoker=route_invoker or TierInvoker(settings),
        task_tier=parse_difficulty(saved_tier),
        route_reason=(f"沿用首跑档位:{saved_tier}",),
        route_source="checkpoint",
    )


def run_manus(
    user_prompt: str = "",
    *,
    model: BaseChatModel | None = None,
    max_steps: int | None = None,
    tools: list | None = None,
    persist_event_log: bool = True,
    thread_id: str | None = None,
    use_checkpoint: bool | None = None,
    checkpoint_path: str | None = None,
    difficulty: str | None = None,
    route_invoker: TierInvoker | None = None,
    attachment_ids: Sequence[str] | None = None,
    owner_id: str = "local",
    attachment_registry: AttachmentMetadataRegistry | None = None,
    run_id: str | None = None,
) -> dict:
    """
    跑一轮 YuManus（含最终 summarize）。

    CA-4：
      - ``thread_id`` 空则新建 UUID；同 id 再次调用会**续跑**（只追加用户消息，不重置 step）。
      - 默认启用 SQLite checkpointer（``CHECKPOINT_ENABLED``）；测试可关或指定 ``checkpoint_path``。

    S2-T0 IMG-CONTRACT：
      - 支持 ``user_prompt`` 与 ``attachment_ids`` 至少一项非空；纯图自动生成占位描述避免空文本分类出错；
      - 发送前校验附件归属并绑定至 ``(thread_id, run_id)``，运行期间持有短期 pin 防止并发清理。

    MULTI-AGENT-ROUTE：
      - ``difficulty``：任务难度（low/mid/high 或 easy/medium/hard），传了即按档位表分模型调用；
      - ``route_invoker``：可注入调用器（单测用假模型工厂）；
      - 结果附 ``route_tier`` / ``call_records`` / ``call_stats``。

    返回中含 ``thread_id``，便于客户端续聊 / 调 ``read_thread_state``。
    """
    settings = get_settings()
    raw_att = [str(a).strip() for a in (attachment_ids or ()) if str(a or "").strip()]
    effective_prompt = user_prompt
    if raw_att:
        norm = normalize_multimodal_input(user_prompt, raw_att, settings=settings)
        effective_prompt = norm.effective_message
    route = _resolve_route(
        settings, model, difficulty, route_invoker, user_prompt=effective_prompt
    )
    with use_route(route):
        result = _run_manus_inner(
            user_prompt,
            settings=settings,
            model=model,
            route=route,
            max_steps=max_steps,
            tools=tools,
            persist_event_log=persist_event_log,
            thread_id=thread_id,
            use_checkpoint=use_checkpoint,
            checkpoint_path=checkpoint_path,
            attachment_ids=raw_att,
            owner_id=owner_id,
            attachment_registry=attachment_registry,
            run_id=run_id,
        )
    return {**result, **_route_result_fields(route)}


def _run_manus_inner(
    user_prompt: str,
    *,
    settings: Any,
    model: BaseChatModel | None,
    route: RouteContext | None,
    max_steps: int | None,
    tools: list | None,
    persist_event_log: bool,
    thread_id: str | None,
    use_checkpoint: bool | None,
    checkpoint_path: str | None,
    attachment_ids: Sequence[str] | None = None,
    owner_id: str = "local",
    attachment_registry: AttachmentMetadataRegistry | None = None,
    run_id: str | None = None,
) -> dict:
    """``run_manus`` 主体（原实现）：开路由时图节点各取档位模型，规则快路径用 low 档模型。"""
    if route is not None:
        llm = route.model_for("long_mem_rules")
    else:
        llm = model or build_chat_model(settings)
    tool_list = tools if tools is not None else load_agent_tools(settings)

    enabled = settings.checkpoint_enabled if use_checkpoint is None else use_checkpoint
    checkpointer = None
    db_path = checkpoint_path or str(resolve_checkpoint_path(settings))
    if enabled:
        checkpointer = get_sqlite_checkpointer(
            settings,
            path=db_path,
        )

    raw_tid = normalize_client_thread_id(thread_id)
    graph = build_manus_graph(
        None if route is not None else llm, tool_list, checkpointer=checkpointer, route=route
    )
    if raw_tid:
        resumed = bool(checkpointer and thread_has_state(graph, raw_tid))
        ingress = prepare_ingress(
            user_prompt,
            thread_id=raw_tid,
            max_steps=max_steps,
            resume=resumed,
            settings=settings,
            attachment_ids=attachment_ids,
            owner_id=owner_id,
            attachment_registry=attachment_registry,
            run_id=run_id,
        )
    else:
        ingress = prepare_ingress(
            user_prompt,
            thread_id=None,
            max_steps=max_steps,
            resume=False,
            settings=settings,
            attachment_ids=attachment_ids,
            owner_id=owner_id,
            attachment_registry=attachment_registry,
            run_id=run_id,
        )
    tid = ingress.thread_id
    steps = ingress.max_steps
    graph_input = ingress.invoke_input
    reg = attachment_registry or get_attachment_registry()
    if ingress.attachment_ids:
        reg.pin(ingress.attachment_ids)
    try:
        return _run_manus_after_ingress(
            ingress=ingress,
            user_prompt=ingress.message,
            settings=settings,
            llm=llm,
            graph=graph,
            checkpointer=checkpointer,
            db_path=db_path,
            task_store=get_task_store(settings, path=db_path),
            persist_event_log=persist_event_log,
            route=route,
        )
    finally:
        if ingress.attachment_ids:
            reg.unpin(ingress.attachment_ids)


def _run_manus_after_ingress(
    *,
    ingress: Any,
    user_prompt: str,
    settings: Any,
    llm: BaseChatModel,
    graph: Any,
    checkpointer: Any,
    db_path: str,
    task_store: Any,
    persist_event_log: bool,
    route: RouteContext | None,
) -> dict:
    """入图后主运行逻辑（确保外层统一 pin/unpin 附件引用不泄漏）。"""
    tid = ingress.thread_id
    steps = ingress.max_steps
    graph_input = ingress.invoke_input
    _ = (checkpointer, route)
    # S6：任务名片（与 checkpoint 同库另表）；开跑登记
    task_store.mark_running(tid, thread_id=tid, title=ingress.message)

    # LONG-MEM V2/M1：开跑规则快路径（触发→抽取→写 agent.md；去重；可观测）
    rules_outcome = get_long_memory().maybe_remember_rules(
        ingress.message,
        llm,
        settings=settings,
    )
    if _rules_fastpath_should_early_exit(rules_outcome):
        result = _remember_rules_graph_result(
            rules_outcome, user_prompt=user_prompt
        )
        persisted = RunLogMemory(ingress.run_id).flush_via_persist(
            thread_id=tid,
            user_prompt=user_prompt,
            result=result,
            task_store=task_store,
            run_id=ingress.run_id,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=[],
            existing_committed_run_ids=[],
        )
        ver = resolve_verification_state(
            result,
            status="completed",
            end_reason=result.get("end_reason") or "",
        )
        return {
            "answer": result["final_answer"],
            "final_answer": result["final_answer"],
            "status": "completed",
            "end_reason": result.get("end_reason") or "",
            "verification": ver.verification,
            "verification_reason": ver.reason,
            "steps": 0,
            "step_logs": list(result.get("step_logs") or []),
            "messages": result.get("messages") or [],
            "plan": [],
            "plan_skipped": True,
            "plan_step_index": 0,
            "plan_status": [],
            "plan_version": 0,
            "replan_count": 0,
            "plan_blockers": "",
            "thread_id": tid,
            "task_id": tid,
            "event_log": persisted.get("event_snapshot") or {},
            "run_id": ingress.run_id,
            "long_mem_rules_written": bool(rules_outcome.written),
            "long_mem_rules_reason": rules_outcome.reason,
        }

    recursion = max(steps * 4, 24)
    # 始终带 thread/run/path，供图内 persist_run 与无 checkpointer 时读取
    config = thread_config(
        tid,
        recursion_limit=recursion,
        run_id=ingress.run_id,
        checkpoint_path=db_path,
    )

    result = graph.invoke(graph_input, config=config)

    # CA-6：invoke 路径遇 interrupt 时结果里带 __interrupt__，尚未写完
    if isinstance(result, dict) and result.get("__interrupt__"):
        payload = _extract_interrupt_payload(
            {"__interrupt__": result.get("__interrupt__")}
        ) or {}
        task_store.mark_finished(tid, status="waiting_hitl")
        ver_hitl = resolve_verification_state(
            result,
            status="waiting_hitl",
            end_reason="waiting for human approval",
        )
        return {
            "answer": "",
            "final_answer": "",
            "status": "waiting_hitl",
            "end_reason": "waiting for human approval",
            "verification": ver_hitl.verification,
            "verification_reason": ver_hitl.reason,
            "steps": result.get("step", 0),
            "step_logs": list(result.get("step_logs") or []),
            "messages": result.get("messages") or [],
            "plan": list(result.get("plan") or []),
            "plan_skipped": bool(result.get("plan_skipped", True)),
            "plan_step_index": int(result.get("plan_step_index") or 0),
            "plan_status": list(result.get("plan_status") or []),
            "plan_version": int(result.get("plan_version") or 0),
            "replan_count": int(result.get("replan_count") or 0),
            "plan_blockers": str(result.get("plan_blockers") or ""),
            "thread_id": tid,
            "task_id": tid,
            "hitl_proposal": payload,
            "event_log": {},
            "run_id": ingress.run_id,
        }

    logs: list[str] = list(result.get("step_logs") or [])
    if rules_outcome.triggered:
        logs = [_long_mem_rules_log_line(rules_outcome), *logs]
    final = (result.get("final_answer") or "").strip()
    if not final:
        final = "\n".join(logs) if logs else ""

    status = result.get("status", "completed")
    ver = resolve_verification_state(result, status=str(status))
    result = {
        **result,
        "verification": ver.verification,
        "verification_reason": ver.reason,
    }
    # P2：成功路径优先由图内 persist_run 落盘；未标记则兜底（兼容旧图）
    # 原位置：本函数成功返回前的 mark_finished + schedule_flush_events
    if result.get("persist_run_done"):
        event_snapshot = _event_snapshot_only(
            user_prompt=user_prompt,
            result=result,
            run_id=ingress.run_id,
        )
    else:
        persisted = RunLogMemory(ingress.run_id).flush_via_persist(
            thread_id=tid,
            user_prompt=user_prompt,
            result=result,
            task_store=task_store,
            run_id=ingress.run_id,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=list(result.get("suppressed_run_ids") or []),
            existing_committed_run_ids=list(result.get("committed_run_ids") or []),
        )
        event_snapshot = persisted["event_snapshot"]
        if str(status) != "cancelled":
            result = {
                **result,
                "committed_run_ids": list(persisted.get("committed_run_ids") or []),
            }

    return {
        "answer": final,
        "final_answer": final,
        "status": status,
        "end_reason": result.get("end_reason") or "",
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "steps": result.get("step", 0),
        "step_logs": logs,
        "messages": result.get("messages") or [],
        "plan": list(result.get("plan") or []),
        "plan_skipped": bool(result.get("plan_skipped", True)),
        "plan_step_index": int(result.get("plan_step_index") or 0),
        "plan_status": list(result.get("plan_status") or []),
        "plan_version": int(result.get("plan_version") or 0),
        "replan_count": int(result.get("replan_count") or 0),
        "plan_blockers": str(result.get("plan_blockers") or ""),
        "thread_id": tid,
        "task_id": tid,
        "event_log": event_snapshot,
        "run_id": ingress.run_id,
        "attachment_ids": list(ingress.attachment_ids),
        "attachment_refs": list(ingress.attachment_refs),
        "long_mem_rules_written": bool(rules_outcome.written),
        "long_mem_rules_reason": rules_outcome.reason if rules_outcome.triggered else "",
    }


def iter_manus_events(
    user_prompt: str = "",
    *,
    model: BaseChatModel | None = None,
    max_steps: int | None = None,
    tools: list | None = None,
    persist_event_log: bool = True,
    thread_id: str | None = None,
    use_checkpoint: bool | None = None,
    checkpoint_path: str | None = None,
    difficulty: str | None = None,
    route_invoker: TierInvoker | None = None,
    attachment_ids: Sequence[str] | None = None,
    owner_id: str = "local",
    attachment_registry: AttachmentMetadataRegistry | None = None,
    run_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    """
    CA-5 + SSE-TOK：按图节点产出事件，并转发 summarize 正文 token。

    事件类型：
      - start：开跑（含 thread_id/task_id；ROUTE-SSE 附 route_tier/route_source/route_reason）
      - node：某节点刚跑完的摘要
      - token：summarize 正文增量（``delta``）
      - done：最终答复与状态（ROUTE-SSE 附 route_tier/call_records/call_stats）
      - error：异常

    ROUTE-SSE：与 ``run_manus`` 共用 ``_resolve_route`` 决定单一模型 / 多模型路由；
    ``difficulty`` 显式指定档位，``route_invoker`` 供单测注入假模型工厂。
    S2-T0/T3：支持 ``attachment_ids`` 绑定与流式入口共用入图逻辑。
    """
    settings = get_settings()
    raw_att = [str(a).strip() for a in (attachment_ids or ()) if str(a or "").strip()]
    effective_prompt = user_prompt
    if raw_att:
        norm = normalize_multimodal_input(user_prompt, raw_att, settings=settings)
        effective_prompt = norm.effective_message
    route = _resolve_route(
        settings, model, difficulty, route_invoker, user_prompt=effective_prompt
    )
    if route is not None:
        llm = route.model_for("long_mem_rules")
    else:
        llm = model or build_chat_model(settings)
    tool_list = tools if tools is not None else load_agent_tools(settings)

    # HITL 依赖 checkpointer；开启 HITL 时强制落库，否则 interrupt 无法 resume
    enabled = settings.checkpoint_enabled if use_checkpoint is None else use_checkpoint
    if settings.hitl_enabled:
        enabled = True
    checkpointer = None
    db_path = checkpoint_path or str(resolve_checkpoint_path(settings))
    if enabled:
        checkpointer = get_sqlite_checkpointer(settings, path=db_path)

    raw_tid = normalize_client_thread_id(thread_id)
    graph = build_manus_graph(
        None if route is not None else llm, tool_list, checkpointer=checkpointer, route=route
    )
    if raw_tid:
        resumed = bool(checkpointer and thread_has_state(graph, raw_tid))
        ingress = prepare_ingress(
            user_prompt,
            thread_id=raw_tid,
            max_steps=max_steps,
            resume=resumed,
            settings=settings,
            attachment_ids=raw_att,
            owner_id=owner_id,
            attachment_registry=attachment_registry,
            run_id=run_id,
        )
    else:
        resumed = False
        ingress = prepare_ingress(
            user_prompt,
            thread_id=None,
            max_steps=max_steps,
            resume=False,
            settings=settings,
            attachment_ids=raw_att,
            owner_id=owner_id,
            attachment_registry=attachment_registry,
            run_id=run_id,
        )
    tid = ingress.thread_id
    rid = ingress.run_id
    steps = ingress.max_steps
    graph_input = dict(ingress.invoke_input)
    if route is not None:
        graph_input["route_tier"] = route.task_tier

    task_store = get_task_store(settings, path=db_path)
    task_store.mark_running(tid, thread_id=tid, title=ingress.message)

    recursion = max(steps * 4, 24)
    config = thread_config(
        tid,
        recursion_limit=recursion,
        run_id=rid,
        checkpoint_path=db_path,
    )

    yield {
        "type": "start",
        "thread_id": tid,
        "task_id": tid,
        "resumed": resumed,
        "message_preview": _preview_text(ingress.message, limit=120),
        "run_id": rid,
        "attachment_ids": list(ingress.attachment_ids),
        "attachment_refs": list(ingress.attachment_refs),
        **_route_start_fields(route),
    }

    # LONG-MEM V2/M1：流式路径规则快路径 + 可观测事件
    with use_route(route):
        rules_outcome = get_long_memory().maybe_remember_rules(
            ingress.message,
            llm,
            settings=settings,
        )
    if rules_outcome.triggered:
        yield _long_mem_rules_event(
            rules_outcome, thread_id=tid, run_id=rid
        )
    if _rules_fastpath_should_early_exit(rules_outcome):
        result = _remember_rules_graph_result(
            rules_outcome, user_prompt=user_prompt
        )
        RunLogMemory(rid).flush_via_persist(
            thread_id=tid,
            user_prompt=user_prompt,
            result=result,
            task_store=task_store,
            run_id=rid,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=[],
            existing_committed_run_ids=[],
        )
        ver_early = resolve_verification_state(
            result,
            status="completed",
            end_reason=result.get("end_reason") or "",
        )
        yield {
            "type": "done",
            "thread_id": tid,
            "task_id": tid,
            "status": "completed",
            "end_reason": result.get("end_reason") or "",
            "verification": ver_early.verification,
            "verification_reason": ver_early.reason,
            "steps": 0,
            "answer": result["final_answer"],
            "final_answer": result["final_answer"],
            "plan": [],
            "run_id": rid,
            "long_mem_rules_written": bool(rules_outcome.written),
            "long_mem_rules_reason": rules_outcome.reason,
            **_route_result_fields(route),
        }
        return

    last_values: dict[str, Any] = {}
    hitl_pending = False
    try:
        stream_iter = graph.stream(
            graph_input,
            config=config,
            stream_mode=["updates", "custom"],
        )
        for ev in _iter_with_route(
            route,
            _consume_graph_stream(stream_iter, tid=tid, last_values=last_values, run_id=rid),
        ):
            if ev.get("type") == "hitl_required":
                hitl_pending = True
                task_store.mark_finished(tid, status="waiting_hitl")
                yield ev
                return
            if ev.get("type") == "cancelled":
                yield ev
                yield _finish_cancelled_run(
                    tid=tid,
                    last_values=last_values,
                    user_prompt=user_prompt,
                    persist_event_log=persist_event_log,
                    task_store=task_store,
                    run_id=rid,
                    graph=graph,
                    config=config,
                )
                return
            yield ev
    except Exception as exc:  # noqa: BLE001
        task_store.mark_finished(tid, status="error")
        ver_err = resolve_verification_state(status="error", end_reason=str(exc))
        yield {
            "type": "error",
            "error": str(exc),
            "verification": ver_err.verification,
            "verification_reason": ver_err.reason,
            "thread_id": tid,
            "task_id": tid,
            "run_id": rid,
        }
        return

    logs: list[str] = list(last_values.get("step_logs") or [])
    if rules_outcome.triggered:
        logs = [_long_mem_rules_log_line(rules_outcome), *logs]
    final = (last_values.get("final_answer") or "").strip()
    if not final:
        final = "\n".join(logs) if logs else ""
    status = last_values.get("status", "completed")
    ver = resolve_verification_state(last_values, status=str(status))
    result_for_log = {
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "step": last_values.get("step", 0),
        "step_logs": logs,
        "messages": last_values.get("messages") or [],
        "final_answer": final,
    }
    # P2：persist_run 节点已落盘则跳过；否则兜底
    # 原位置：iter_manus_events 正常 done 前的 mark_finished + flush
    if not last_values.get("persist_run_done"):
        persisted = RunLogMemory(rid).flush_via_persist(
            thread_id=tid,
            user_prompt=user_prompt,
            result=result_for_log,
            task_store=task_store,
            run_id=rid,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=list(
                last_values.get("suppressed_run_ids") or []
            ),
            existing_committed_run_ids=list(
                last_values.get("committed_run_ids") or []
            ),
        )
        if str(status) != "cancelled":
            last_values["committed_run_ids"] = list(
                persisted.get("committed_run_ids") or []
            )

    yield {
        "type": "done",
        "thread_id": tid,
        "task_id": tid,
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
        "verification": ver.verification,
        "verification_reason": ver.reason,
        "steps": last_values.get("step", 0),
        "answer": final,
        "final_answer": final,
        "plan": list(last_values.get("plan") or []),
        "run_id": rid,
        "long_mem_rules_written": bool(rules_outcome.written),
        "long_mem_rules_reason": (
            rules_outcome.reason if rules_outcome.triggered else ""
        ),
        **_route_result_fields(route),
    }


def iter_manus_hitl_resume(
    thread_id: str,
    *,
    decision: str,
    note: str = "",
    model: BaseChatModel | None = None,
    tools: list | None = None,
    persist_event_log: bool = True,
    checkpoint_path: str | None = None,
    difficulty: str | None = None,
    route_invoker: TierInvoker | None = None,
) -> Iterator[dict[str, Any]]:
    """
    CA-6：人对 hitl_required 做出 approve/reject 后，用 Command(resume=…) 继续跑图。

    可能再次 yield hitl_required（一次多个写工具逐个批），或最终 done。

    ROUTE-SSE T1：续跑前从 checkpoint 读回首跑档位，有则按同一档位重建路由继续跑
    （``difficulty`` 显式传入时以其为准）；``hitl_resumed`` / ``done`` 附路由字段。
    调用统计只含本次续跑的调用。
    """
    settings = get_settings()
    tool_list = tools if tools is not None else load_agent_tools(settings)
    db_path = checkpoint_path or str(resolve_checkpoint_path(settings))
    checkpointer = get_sqlite_checkpointer(settings, path=db_path)
    route = _resolve_resume_route(
        settings, model, difficulty, _saved_route_tier(checkpointer, thread_id), route_invoker
    )
    llm = None if route is not None else (model or build_chat_model(settings))
    task_store = get_task_store(settings, path=db_path)
    task_store.mark_running(thread_id, thread_id=thread_id, title="(hitl resume)")

    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer, route=route)
    # 先读 checkpoint 里本轮 run_id，HITL 必须复用（禁止新发号导致消息打标与晋升不一致）
    existing_run_id = ""
    try:
        snap = graph.get_state(thread_config(thread_id, checkpoint_path=db_path))
        existing_run_id = str((snap.values or {}).get("run_id") or "").strip()
    except Exception:  # noqa: BLE001
        existing_run_id = ""
    hitl_run_id = prepare_hitl_resume(thread_id, run_id=existing_run_id)

    config = thread_config(
        thread_id,
        recursion_limit=max(settings.max_steps * 4, 24),
        run_id=hitl_run_id,
        checkpoint_path=db_path,
    )
    try:
        # 同一次任务继续：保留 run_id；仅允许再次落盘
        resume_patch: dict[str, Any] = {"run_id": hitl_run_id, "persist_run_done": False}
        if route is not None:
            resume_patch["route_tier"] = route.task_tier
        graph.update_state(config, resume_patch)
    except Exception:  # noqa: BLE001 — 无 checkpoint 时忽略
        pass

    yield {
        "type": "hitl_resumed",
        "thread_id": thread_id,
        "task_id": thread_id,
        "decision": decision,
        "note": note,
        "run_id": hitl_run_id,
        **_route_start_fields(route),
    }

    last_values: dict[str, Any] = {}
    try:
        stream_iter = graph.stream(
            Command(resume={"decision": decision, "note": note}),
            config=config,
            stream_mode=["updates", "custom"],
        )
        for ev in _iter_with_route(
            route,
            _consume_graph_stream(
                stream_iter,
                tid=thread_id,
                last_values=last_values,
                run_id=hitl_run_id,
            ),
        ):
            if ev.get("type") == "hitl_required":
                task_store.mark_finished(thread_id, status="waiting_hitl")
                yield ev
                return
            if ev.get("type") == "cancelled":
                yield ev
                yield _finish_cancelled_run(
                    tid=thread_id,
                    last_values=last_values,
                    user_prompt="(hitl resume)",
                    persist_event_log=persist_event_log,
                    task_store=task_store,
                    run_id=hitl_run_id,
                    graph=graph,
                    config=config,
                )
                return
            yield ev
    except Exception as exc:  # noqa: BLE001
        task_store.mark_finished(thread_id, status="error")
        yield {
            "type": "error",
            "error": str(exc),
            "thread_id": thread_id,
            "task_id": thread_id,
            "run_id": hitl_run_id,
        }
        return

    # resume 后 last_values 可能只有增量；从 checkpoint 快照补全终态
    try:
        snap = graph.get_state(config)
        values = dict(snap.values or {})
        for key in (
            "final_answer",
            "status",
            "step",
            "step_logs",
            "plan",
            "end_reason",
            "last_task_verify",
            "verification",
            "verification_reason",
            "task_type",
            "messages",
        ):
            if key not in last_values or last_values.get(key) in (None, "", [], 0):
                if key in values and values.get(key) not in (None, ""):
                    last_values[key] = values.get(key)
    except Exception:  # noqa: BLE001
        pass

    logs: list[str] = list(last_values.get("step_logs") or [])
    final = (last_values.get("final_answer") or "").strip()
    if not final:
        final = "\n".join(logs) if logs else ""
    status = last_values.get("status", "completed")
    ver_resume = resolve_verification_state(last_values, status=str(status))
    result_for_log = {
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
        "verification": ver_resume.verification,
        "verification_reason": ver_resume.reason,
        "step": last_values.get("step", 0),
        "step_logs": logs,
        "messages": last_values.get("messages") or [],
        "final_answer": final,
    }
    # P2：图内 persist_run 已落盘则跳过；原位置见 persist_run 模块头 #3
    if not last_values.get("persist_run_done"):
        persisted = RunLogMemory(hitl_run_id).flush_via_persist(
            thread_id=thread_id,
            user_prompt="(hitl resume)",
            result=result_for_log,
            task_store=task_store,
            run_id=hitl_run_id,
            persist_event_log=persist_event_log,
            existing_suppressed_run_ids=list(
                last_values.get("suppressed_run_ids") or []
            ),
            existing_committed_run_ids=list(
                last_values.get("committed_run_ids") or []
            ),
        )
        if str(status) != "cancelled":
            last_values["committed_run_ids"] = list(
                persisted.get("committed_run_ids") or []
            )

    yield {
        "type": "done",
        "thread_id": thread_id,
        "task_id": thread_id,
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
        "verification": ver_resume.verification,
        "verification_reason": ver_resume.reason,
        "steps": last_values.get("step", 0),
        "answer": final,
        "final_answer": final,
        "plan": list(last_values.get("plan") or []),
        "run_id": hitl_run_id,
        **_route_result_fields(route),
    }


def read_thread_state(
    thread_id: str,
    *,
    model: BaseChatModel | None = None,
    tools: list | None = None,
    checkpoint_path: str | None = None,
) -> dict:
    """读取 SQLite 中某 thread 的**当前**状态摘要（不跑模型）。"""
    settings = get_settings()
    llm = model or build_chat_model(settings)
    tool_list = tools if tools is not None else load_agent_tools(settings)
    checkpointer = get_sqlite_checkpointer(settings, path=checkpoint_path)
    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer)
    return get_thread_state(graph, thread_id)


def read_thread_history(
    thread_id: str,
    *,
    limit: int = 20,
    model: BaseChatModel | None = None,
    tools: list | None = None,
    checkpoint_path: str | None = None,
) -> list[dict]:
    """读取某 thread 的 checkpoint 历史列表。"""
    settings = get_settings()
    llm = model or build_chat_model(settings)
    tool_list = tools if tools is not None else load_agent_tools(settings)
    checkpointer = get_sqlite_checkpointer(settings, path=checkpoint_path)
    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer)
    return get_thread_history(graph, thread_id, limit=limit)
