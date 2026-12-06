"""
一轮 run 结束时的落盘收口（event log + 任务终态）。

命名说明：用 persist_run 强调「归档落盘」，避免 finalize 被理解成「结束一切」。
图内节点名可在 P2 再定为 persist_run / finalize。

--------------------------------------------------------------------------
原始落点（P1 收编 → P2 成功路径改由图内 ``persist_run`` 节点主写）：

1. ``app/manus.py`` · ``run_manus`` 成功返回前
   - 现：若 ``persist_run_done`` 则跳过 flush（仅拼 API 快照）

2. ``app/manus.py`` · ``iter_manus_events`` 正常 ``done`` 之前
   - 现：同上，有 ``persist_run_done`` 则跳过

3. ``app/manus.py`` · ``iter_manus_hitl_resume`` 最终 ``done`` 之前
   - 现：同上

4. ``app/manus.py`` · ``_finish_cancelled_run``
   - 仍直接调本模块（取消进不了图内节点）

未收编：``waiting_hitl`` / ``error`` 等仅 ``mark_finished``。
--------------------------------------------------------------------------

过程中的 ``messages`` / ``step_logs`` 追加、工具写文件、checkpoint 中途落库
不属于本模块（见 GRAPH-PHASES 结束收尾计划 §2）。

ATTEMPT-HIST / MEM-LAYERS：
- ``cancelled`` → 幂等写入 ``suppressed_run_ids``，不晋升会话
- 其它终态 → 幂等写入 ``committed_run_ids``（会话晋升）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from app.context.events import (
    EventLog,
    flush_event_log_sync,
    schedule_flush_events,
    take_and_finalize_run_event_log,
)


def append_run_id_list(
    existing: Sequence[str] | None,
    run_id: str,
) -> list[str]:
    """
    幂等把 ``run_id`` 追加进字符串名单（committed / suppressed 共用）。

    已存在则返回去重副本；空 ``run_id`` 不写入。
    """
    base = [str(x).strip() for x in (existing or []) if str(x).strip()]
    rid = (run_id or "").strip()
    if not rid:
        return list(base)
    if rid in base:
        return list(base)
    return base + [rid]


def append_suppressed_run_id(
    existing: Sequence[str] | None,
    run_id: str,
) -> list[str]:
    """幂等追加到表面隐藏名单（委托 ``append_run_id_list``）。"""
    return append_run_id_list(existing, run_id)


def append_committed_run_id(
    existing: Sequence[str] | None,
    run_id: str,
) -> list[str]:
    """幂等追加到已提交会话名单（短期 → 会话晋升）。"""
    return append_run_id_list(existing, run_id)


def persist_run_artifacts(
    *,
    thread_id: str,
    user_prompt: str,
    result: dict[str, Any],
    task_store: Any | None = None,
    run_id: str = "",
    persist_event_log: bool = True,
    event_log_directory: Path | None = None,
    flush_sync: bool = False,
    existing_suppressed_run_ids: Sequence[str] | None = None,
    existing_committed_run_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """
    统一本轮结束落盘：任务名片终态 + event log 写盘 + 会话提交策略。

    P4：优先取出过程中逐步追加的 EventLog 缓冲再补 run_end；
    无缓冲时回退为一次性从 result 组装。

    - ``cancelled``：flush 日志；本 run → ``suppressed_run_ids``；不晋升
    - 其它终态：flush 日志；本 run → ``committed_run_ids``（晋升）
    """
    tid = (thread_id or "").strip()
    status = str(result.get("status") or "completed")
    if task_store is not None and tid:
        task_store.mark_finished(tid, status=status)

    rid = (run_id or "").strip()
    event_log: EventLog = take_and_finalize_run_event_log(
        rid,
        user_prompt=user_prompt,
        result=result,
    )
    path: Path | None = None
    if persist_event_log:
        if flush_sync:
            path = flush_event_log_sync(event_log, directory=event_log_directory)
        else:
            schedule_flush_events(event_log, directory=event_log_directory)

    effective_rid = event_log.run_id or rid
    from app.context.memories import SessionMemory

    session = SessionMemory(
        committed_run_ids=list(existing_committed_run_ids or []),
        suppressed_run_ids=list(existing_suppressed_run_ids or []),
        commit_mode=True,
    )
    if status == "cancelled":
        session.suppress(effective_rid)
    else:
        session.promote(effective_rid)
    lists = session.as_state_patch()

    return {
        "thread_id": tid,
        "run_id": event_log.run_id,
        "status": status,
        "event_log": event_log,
        "event_snapshot": event_log.snapshot(),
        "event_log_path": str(path) if path else "",
        "suppressed_run_ids": list(lists.get("suppressed_run_ids") or []),
        "committed_run_ids": list(lists.get("committed_run_ids") or []),
    }
