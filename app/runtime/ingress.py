"""
图外开跑管道：校验 / 规范化 / 清取消旗标 / 拼 invoke_input。

不负责 query_rewrite / plan_clf（仍在图内）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import HumanMessage

from app.config import Settings, get_settings
from app.context.memories.run_log import RunLogMemory
from app.context.memories.short_term import ShortTermMemory
from app.graph.checkpointing import new_thread_id
from app.runtime.cancel_registry import begin_run


@dataclass
class IngressContext:
    """
    入图前准备结果：门面用 invoke_input 直接 stream/invoke。

    run_id 由后端在本轮生成，供 SSE 回传与按 run 协作取消。
    """

    thread_id: str
    thread_is_new: bool
    message: str
    max_steps: int
    cancel_cleared: bool
    resume: bool
    invoke_input: dict[str, Any]
    run_id: str
    # 预留：鉴权 / 限流 / 服务端 stitch 等（本次不填）
    user_id: str = ""
    rate_limit_ok: bool = True
    client_meta: dict[str, Any] = field(default_factory=dict)
    stitch_parts: list[str] = field(default_factory=list)


def _user_message(message: str, *, run_id: str = "") -> HumanMessage:
    """
    构造本轮用户消息；有 run_id 时写入 additional_kwargs，供表面历史按 attempt 过滤。
    """
    rid = (run_id or "").strip()
    if rid:
        return HumanMessage(content=message, additional_kwargs={"run_id": rid})
    return HumanMessage(content=message)


def build_fresh_invoke_input(
    message: str,
    max_steps: int,
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """
    构造新会话的完整图初始 state（与历史 _fresh_input 对齐）。

    用户消息打 run_id；短期记忆用初值；suppressed_run_ids 为空。
    """
    rid = (run_id or "").strip()
    data: dict[str, Any] = {
        "messages": [_user_message(message, run_id=rid)],
        "max_steps": max_steps,
        # 会话投影派生（跨轮保留容器；新会话从空开始）
        "rolling_summary": "",
        "summary_through_turn": -1,
        "summary_pending_rules": "",
        "summary_pending_turn_count": 0,
        "suppressed_run_ids": [],
        "committed_run_ids": [],
    }
    data.update(ShortTermMemory.for_new_run(rid))
    return data


def build_resume_invoke_input(message: str, *, run_id: str = "") -> dict[str, Any]:
    """
    构造续聊增量输入：追加用户消息，并重置本轮短期记忆。

    不覆盖 suppressed / committed / rolling_summary，以免冲掉会话侧策略与摘要。
    """
    rid = (run_id or "").strip()
    data: dict[str, Any] = {
        "messages": [_user_message(message, run_id=rid)],
    }
    data.update(ShortTermMemory.for_new_run(rid))
    return data


def normalize_client_thread_id(thread_id: str | None) -> str | None:
    """
    规范化客户端传入的 thread_id。

    空串、以及前端曾误用的占位符 ``(pending)`` / ``pending``，一律视为「未传」，
    由调用方新建 UUID，避免脏 checkpoint 被续聊。
    """
    tid = (thread_id or "").strip()
    if not tid:
        return None
    if tid.lower() in {"(pending)", "pending"}:
        return None
    return tid


def prepare_ingress(
    message: str,
    *,
    thread_id: str | None = None,
    max_steps: int | None = None,
    resume: bool = False,
    settings: Settings | None = None,
) -> IngressContext:
    """
    图外开跑准备：规范化文本与步数、生成/沿用 thread_id、清取消旗标、拼 invoke_input。

    - resume=False：完整初始 state。
    - resume=True：续聊增量（调用方须已确认该 tid 有 checkpoint）。
    - 不做半截多段合并、不做语义改写。
    """
    cfg = settings or get_settings()
    text = (message or "").strip()
    raw_tid = normalize_client_thread_id(thread_id)
    thread_is_new = not bool(raw_tid)
    tid = raw_tid or new_thread_id()
    steps = int(max_steps if max_steps is not None else cfg.max_steps)
    steps = max(1, steps)

    run_id = str(uuid.uuid4())
    begin_run(tid, run_id)
    # 运行日志：开跑建立过程缓冲（结束 persist 再 flush）
    RunLogMemory.begin(run_id, text)
    # LONG-MEM V1：开跑刷新工作根长期记忆 cache（只读；写入在 V2/V3）
    from app.context.long_mem import refresh_long_mem_on_ingress

    refresh_long_mem_on_ingress(settings=cfg)
    invoke_input = (
        build_resume_invoke_input(text, run_id=run_id)
        if resume
        else build_fresh_invoke_input(text, steps, run_id=run_id)
    )

    return IngressContext(
        thread_id=tid,
        thread_is_new=thread_is_new,
        message=text,
        max_steps=steps,
        cancel_cleared=True,
        resume=bool(resume),
        invoke_input=invoke_input,
        run_id=run_id,
    )


def prepare_hitl_resume(thread_id: str, *, run_id: str = "") -> str:
    """
    HITL 恢复前准备：复用本轮已有 ``run_id``（同一 attempt），清取消旗标。

    - 传入 / 已有 ``run_id`` → 继续用，不新发号（与用户句打标、会话晋升一致）。
    - 仅当完全没有可用 id 时才新生成（兜底）。
    - 若该 run 的 EventLog 缓冲仍在，不重建，以免冲掉 HITL 前过程事件。
    """
    tid = (thread_id or "").strip()
    rid = (run_id or "").strip() or str(uuid.uuid4())
    if tid:
        begin_run(tid, rid)
    # 同 run_id 续用缓冲；无缓冲才新建
    RunLogMemory.begin(rid, "(hitl resume)")
    return rid
