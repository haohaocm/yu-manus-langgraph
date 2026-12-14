"""Manus 运行门面：组装模型 / 工具 / 图，并返回统一结果字典；CA-5 提供事件流。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.config import get_settings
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
from app.context.events import append_run_event, mirror_step_logs
from app.runtime.cancel_registry import is_cancelled
from app.context.long_mem import get_long_memory
from app.context.long_mem.store import RememberRulesOutcome
from app.context.memories import RunLogMemory, SessionMemory
from app.runtime.ingress import prepare_hitl_resume, prepare_ingress
from app.tasks.store import get_task_store
from app.tools.loader import load_agent_tools


def _remember_rules_graph_result(
    outcome: RememberRulesOutcome,
    *,
    user_prompt: str,
) -> dict[str, Any]:
    """把规则快路径结果收成与图终态相近的 dict，供落盘与 API 返回。"""
    return {
        "final_answer": outcome.message,
        "status": "completed",
        "end_reason": "long_mem_rules_early_exit",
        "step": 0,
        "step_logs": [
            f"long_mem_rules : wrote={len(outcome.rules)} early_exit=1 "
            f"reason={outcome.reason}"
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
        "long_mem_rules_written": True,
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
    logs: list[str] = list(last_values.get("step_logs") or [])
    # 轻量保留已发生步骤痕迹，便于 UI；不是完整 summarize 节点
    final = "\n".join(logs[-5:]) if logs else ""
    result_for_log = {
        "status": "cancelled",
        "end_reason": patch.get("end_reason") or "user cancelled",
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


def run_manus(
    user_prompt: str,
    *,
    model: BaseChatModel | None = None,
    max_steps: int | None = None,
    tools: list | None = None,
    persist_event_log: bool = True,
    thread_id: str | None = None,
    use_checkpoint: bool | None = None,
    checkpoint_path: str | None = None,
) -> dict:
    """
    跑一轮 YuManus（含最终 summarize）。

    CA-4：
      - ``thread_id`` 空则新建 UUID；同 id 再次调用会**续跑**（只追加用户消息，不重置 step）。
      - 默认启用 SQLite checkpointer（``CHECKPOINT_ENABLED``）；测试可关或指定 ``checkpoint_path``。

    返回中含 ``thread_id``，便于客户端续聊 / 调 ``read_thread_state``。
    """
    settings = get_settings()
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

    raw_tid = (thread_id or "").strip()
    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer)
    if raw_tid:
        resumed = bool(checkpointer and thread_has_state(graph, raw_tid))
        ingress = prepare_ingress(
            user_prompt,
            thread_id=raw_tid,
            max_steps=max_steps,
            resume=resumed,
            settings=settings,
        )
    else:
        ingress = prepare_ingress(
            user_prompt,
            thread_id=None,
            max_steps=max_steps,
            resume=False,
            settings=settings,
        )
    tid = ingress.thread_id
    steps = ingress.max_steps
    graph_input = ingress.invoke_input

    # S6：任务名片（与 checkpoint 同库另表）；开跑登记
    task_store = get_task_store(settings, path=db_path)
    task_store.mark_running(tid, thread_id=tid, title=ingress.message)

    # LONG-MEM V2：开跑规则快路径（触发→抽取→写 agent.md；仅记规则可早退）
    rules_outcome = get_long_memory().maybe_remember_rules(
        ingress.message,
        llm,
        settings=settings,
    )
    if rules_outcome.written and rules_outcome.early_exit:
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
        return {
            "answer": result["final_answer"],
            "final_answer": result["final_answer"],
            "status": "completed",
            "end_reason": result.get("end_reason") or "",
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
            "long_mem_rules_written": True,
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
        return {
            "answer": "",
            "final_answer": "",
            "status": "waiting_hitl",
            "end_reason": "waiting for human approval",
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
    final = (result.get("final_answer") or "").strip()
    if not final:
        final = "\n".join(logs) if logs else ""

    status = result.get("status", "completed")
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
    }


def iter_manus_events(
    user_prompt: str,
    *,
    model: BaseChatModel | None = None,
    max_steps: int | None = None,
    tools: list | None = None,
    persist_event_log: bool = True,
    thread_id: str | None = None,
    use_checkpoint: bool | None = None,
    checkpoint_path: str | None = None,
) -> Iterator[dict[str, Any]]:
    """
    CA-5 + SSE-TOK：按图节点产出事件，并转发 summarize 正文 token。

    事件类型：
      - start：开跑（含 thread_id/task_id）
      - node：某节点刚跑完的摘要
      - token：summarize 正文增量（``delta``）
      - done：最终答复与状态
      - error：异常
    """
    settings = get_settings()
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

    raw_tid = (thread_id or "").strip()
    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer)
    if raw_tid:
        resumed = bool(checkpointer and thread_has_state(graph, raw_tid))
        ingress = prepare_ingress(
            user_prompt,
            thread_id=raw_tid,
            max_steps=max_steps,
            resume=resumed,
            settings=settings,
        )
    else:
        resumed = False
        ingress = prepare_ingress(
            user_prompt,
            thread_id=None,
            max_steps=max_steps,
            resume=False,
            settings=settings,
        )
    tid = ingress.thread_id
    rid = ingress.run_id
    steps = ingress.max_steps
    graph_input = ingress.invoke_input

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
    }

    # LONG-MEM V2：流式路径同样支持规则快路径早退
    rules_outcome = get_long_memory().maybe_remember_rules(
        ingress.message,
        llm,
        settings=settings,
    )
    if rules_outcome.written and rules_outcome.early_exit:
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
        yield {
            "type": "done",
            "thread_id": tid,
            "task_id": tid,
            "status": "completed",
            "end_reason": result.get("end_reason") or "",
            "steps": 0,
            "answer": result["final_answer"],
            "final_answer": result["final_answer"],
            "plan": [],
            "run_id": rid,
            "long_mem_rules_written": True,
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
        for ev in _consume_graph_stream(
            stream_iter, tid=tid, last_values=last_values, run_id=rid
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
        yield {
            "type": "error",
            "error": str(exc),
            "thread_id": tid,
            "task_id": tid,
            "run_id": rid,
        }
        return

    logs: list[str] = list(last_values.get("step_logs") or [])
    final = (last_values.get("final_answer") or "").strip()
    if not final:
        final = "\n".join(logs) if logs else ""
    status = last_values.get("status", "completed")
    result_for_log = {
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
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
        "steps": last_values.get("step", 0),
        "answer": final,
        "final_answer": final,
        "plan": list(last_values.get("plan") or []),
        "run_id": rid,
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
) -> Iterator[dict[str, Any]]:
    """
    CA-6：人对 hitl_required 做出 approve/reject 后，用 Command(resume=…) 继续跑图。

    可能再次 yield hitl_required（一次多个写工具逐个批），或最终 done。
    """
    settings = get_settings()
    llm = model or build_chat_model(settings)
    tool_list = tools if tools is not None else load_agent_tools(settings)
    db_path = checkpoint_path or str(resolve_checkpoint_path(settings))
    checkpointer = get_sqlite_checkpointer(settings, path=db_path)
    task_store = get_task_store(settings, path=db_path)
    task_store.mark_running(thread_id, thread_id=thread_id, title="(hitl resume)")

    graph = build_manus_graph(llm, tool_list, checkpointer=checkpointer)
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
        graph.update_state(
            config,
            {"run_id": hitl_run_id, "persist_run_done": False},
        )
    except Exception:  # noqa: BLE001 — 无 checkpoint 时忽略
        pass

    yield {
        "type": "hitl_resumed",
        "thread_id": thread_id,
        "task_id": thread_id,
        "decision": decision,
        "note": note,
        "run_id": hitl_run_id,
    }

    last_values: dict[str, Any] = {}
    try:
        stream_iter = graph.stream(
            Command(resume={"decision": decision, "note": note}),
            config=config,
            stream_mode=["updates", "custom"],
        )
        for ev in _consume_graph_stream(
            stream_iter,
            tid=thread_id,
            last_values=last_values,
            run_id=hitl_run_id,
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
    result_for_log = {
        "status": status,
        "end_reason": last_values.get("end_reason") or "",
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
        "steps": last_values.get("step", 0),
        "answer": final,
        "final_answer": final,
        "plan": list(last_values.get("plan") or []),
        "run_id": hitl_run_id,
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
