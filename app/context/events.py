"""CE-5：全量 event log——先内存，一轮结束后异步落盘（不分片、不做自动删除）。"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.security.privacy_filter import PrivacyChannel, redact_payload
from app.tools.path_sandbox import get_workspace_root


@dataclass
class EventLog:
    """一轮 run 的内存事件流（S1-T1：写入事件自动按 LOG 通道脱敏）。"""

    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    events: list[dict[str, Any]] = field(default_factory=list)

    def add(self, event_type: str, **payload: Any) -> None:
        """追加一条事件；所有载荷先经 LOG 通道敏感信息脱敏。"""
        safe_payload = redact_payload(payload, channel=PrivacyChannel.LOG)
        self.events.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "type": event_type,
                **safe_payload,
            }
        )

    def snapshot(self) -> list[dict[str, Any]]:
        return list(self.events)

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(e, ensure_ascii=False) for e in self.events) + (
            "\n" if self.events else ""
        )


def build_event_log_from_result(
    *,
    user_prompt: str,
    result: dict[str, Any],
    run_id: str | None = None,
) -> EventLog:
    """从一次 graph 结果一次性组装全量日志（无过程缓冲时的兜底）。"""
    log = EventLog(run_id=run_id or uuid.uuid4().hex[:12])
    log.add("run_start", prompt=user_prompt)
    for i, line in enumerate(result.get("step_logs") or [], start=1):
        log.add("step_log", index=i, text=line)
    log.add(
        "run_end",
        status=result.get("status"),
        end_reason=result.get("end_reason") or "",
        verification=result.get("verification") or "",
        verification_reason=result.get("verification_reason") or "",
        steps=result.get("step", 0),
        final_answer=(result.get("final_answer") or "")[:500],
    )
    return log


# ----- P4：按 run_id 的过程内 EventLog 缓冲（结束只 flush）-----

_buffers: dict[str, EventLog] = {}
_mirrored_steps: dict[str, int] = {}
_buf_lock = threading.Lock()


def reset_run_event_buffers_for_tests() -> None:
    """测试用：清空过程 EventLog 缓冲。"""
    with _buf_lock:
        _buffers.clear()
        _mirrored_steps.clear()


def begin_run_event_log(run_id: str, user_prompt: str) -> EventLog:
    """
    开跑时建立本轮内存 EventLog，并写入 run_start。

    随后由 ``mirror_step_logs`` / ``append_run_event`` 逐步追加；
    结束时 ``take_and_finalize_run_event_log`` 收尾并移出缓冲。
    """
    rid = (run_id or "").strip() or uuid.uuid4().hex[:12]
    log = EventLog(run_id=rid)
    log.add("run_start", prompt=user_prompt or "")
    with _buf_lock:
        _buffers[rid] = log
        _mirrored_steps[rid] = 0
    return log


def get_run_event_log(run_id: str) -> EventLog | None:
    """查询本轮过程缓冲；无则 None。"""
    rid = (run_id or "").strip()
    if not rid:
        return None
    with _buf_lock:
        return _buffers.get(rid)


def append_run_event(run_id: str, event_type: str, **payload: Any) -> None:
    """向本轮缓冲追加一条自定义事件；无缓冲则忽略。"""
    rid = (run_id or "").strip()
    if not rid:
        return
    with _buf_lock:
        log = _buffers.get(rid)
        if log is None:
            return
        log.add(event_type, **payload)


def mirror_step_logs(run_id: str, step_logs: list[str] | None) -> None:
    """
    把 state.step_logs 中尚未镜像的新行追加为 step_log 事件。

    在 stream 节点推进时调用，实现「过程中逐步增加」。
    """
    rid = (run_id or "").strip()
    if not rid:
        return
    lines = [str(x) for x in (step_logs or [])]
    with _buf_lock:
        log = _buffers.get(rid)
        if log is None:
            return
        already = int(_mirrored_steps.get(rid, 0))
        if len(lines) <= already:
            return
        for i, line in enumerate(lines[already:], start=already + 1):
            log.add("step_log", index=i, text=line)
        _mirrored_steps[rid] = len(lines)


def take_and_finalize_run_event_log(
    run_id: str,
    *,
    user_prompt: str,
    result: dict[str, Any],
) -> EventLog:
    """
    取出过程缓冲、补齐未镜像的 step_logs、写入 run_end，并从注册表移除。

    若无缓冲（旧路径/测试未 begin），回退为 ``build_event_log_from_result``。
    """
    rid = (run_id or "").strip()
    with _buf_lock:
        log = _buffers.pop(rid, None) if rid else None
        already = int(_mirrored_steps.pop(rid, 0)) if rid else 0
    if log is None:
        return build_event_log_from_result(
            user_prompt=user_prompt,
            result=result,
            run_id=rid or None,
        )
    lines = [str(x) for x in (result.get("step_logs") or [])]
    if len(lines) > already:
        for i, line in enumerate(lines[already:], start=already + 1):
            log.add("step_log", index=i, text=line)
    log.add(
        "run_end",
        status=result.get("status"),
        end_reason=result.get("end_reason") or "",
        verification=result.get("verification") or "",
        verification_reason=result.get("verification_reason") or "",
        steps=result.get("step", 0),
        final_answer=(result.get("final_answer") or "")[:500],
    )
    return log


def event_log_dir() -> Path:
    root = get_workspace_root()
    path = (root / "artifacts" / "event_logs").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def flush_event_log_sync(log: EventLog, *, directory: Path | None = None) -> Path:
    """同步写入 jsonl；测试与兜底用。"""
    out_dir = directory or event_log_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"{stamp}_{log.run_id}.jsonl"
    path.write_text(log.to_jsonl(), encoding="utf-8")
    return path


def schedule_flush_events(log: EventLog, *, directory: Path | None = None) -> None:
    """
    一轮对话结束后异步落盘（后台线程，不阻塞返回用户答案）。

    说明：比「每条事件同步 fsync」更轻；进程被强杀时可能丢最后一次 flush。
    需要更强耐久时可改为每事件 append（后续加强项）。
    """
    # 拷贝快照，避免线程里读到后续修改
    snapshot = EventLog(run_id=log.run_id, events=log.snapshot())
    target = directory

    def _worker() -> None:
        try:
            flush_event_log_sync(snapshot, directory=target)
        except Exception:
            # 落盘失败不影响主流程；可后续加日志
            pass

    threading.Thread(target=_worker, name=f"event-flush-{log.run_id}", daemon=True).start()
