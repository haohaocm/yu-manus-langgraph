"""
S4-T4（TRACE-VIEW）：按步骤聚合的轨迹面板视图与严格脱敏导出（与 METRICS 口径对账）。

核心职责：
1. 按 ``run_id`` 与 ``step_id`` 聚合单次运行的全部持久化事件：模型档位、检索文件、
   上下文取舍、工具参数摘要、编辑失败行与重试原因、验证结论、耗时与费用；
2. 汇总总费用、总耗时、总 Token 与 ``RunEventStore.summarize_run_metrics``（S0-T6 METRICS 同口径）
   逐项对账，并在 ``metrics_reconciled`` 中显式校验；
3. ``export_redacted_trace`` 剥离全部原图 Base64/data URI、密钥凭据（S1-T1）与私有文件正文，
   确保导出轨迹可安全存档、复查与转为 S4-T5 离线回放夹具。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.config import Settings
from app.runtime.run_events import PersistedRunEvent, RunEventStore
from app.security.privacy_filter import PrivacyChannel, redact_text

# 导出时强制剥离的私有正文/二进制字段名
_PRIVATE_BODY_KEYS: frozenset[str] = frozenset(
    {
        "raw_file_body",
        "file_content",
        "private_body",
        "private_content",
        "prompt_full",
        "image_b64",
        "content_b64",
        "data_uri",
        "raw_bytes",
    }
)

_LINE_NO_RE = re.compile(r"(?:line|第)\s*(\d+)\s*(?:行)?", re.I)


@dataclass
class TraceStepView:
    """单个执行步骤（step_id）的可观测聚合视图。"""

    step_id: str
    seq_range: tuple[int, int]
    model_tier: str = ""
    model_name: str = ""
    retrieved_files: list[str] = field(default_factory=list)
    context_decisions: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    edit_failure_line: int | None = None
    retry_reason: str = ""
    verification_state: str = ""
    duration_ms: float = 0.0
    cost_cny: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    price_sources: list[str] = field(default_factory=list)
    input_digest: str = ""
    model_response_summary: str = ""
    tool_results_summary: list[str] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 字典。"""
        d = asdict(self)
        d["seq_range"] = list(self.seq_range)
        return d


@dataclass
class RunTraceView:
    """一次运行的完整轨迹视图（含与 METRICS 对账结果）。"""

    run_id: str
    thread_id: str
    status: str
    verification_state: str
    steps: list[TraceStepView] = field(default_factory=list)
    total_duration_ms: float = 0.0
    total_cost_cny: float = 0.0
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    cost_by_price_source: dict[str, float] = field(default_factory=dict)
    metrics_reconciled: bool = True

    def to_dict(self) -> dict[str, Any]:
        """序列化为 API 与导出字典。"""
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "status": self.status,
            "verification_state": self.verification_state,
            "total_duration_ms": self.total_duration_ms,
            "total_cost_cny": self.total_cost_cny,
            "total_tokens_in": self.total_tokens_in,
            "total_tokens_out": self.total_tokens_out,
            "cost_by_price_source": dict(self.cost_by_price_source),
            "metrics_reconciled": self.metrics_reconciled,
            "steps": [s.to_dict() for s in self.steps],
        }


def _sanitize_for_export(obj: Any, *, settings: Settings | None = None) -> Any:
    """递归脱敏并彻底剥离原图、密钥与私有正文。"""
    if isinstance(obj, str):
        if "data:image/" in obj and ";base64," in obj:
            return "[IMAGE_REDACTED]"
        return redact_text(obj, channel=PrivacyChannel.LOG, settings=settings)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in _PRIVATE_BODY_KEYS:
                out[k] = "[PRIVATE_BODY_STRIPPED]"
            else:
                out[k] = _sanitize_for_export(v, settings=settings)
        return out
    if isinstance(obj, list):
        return [_sanitize_for_export(x, settings=settings) for x in obj]
    return obj


def _extract_failure_line(payload: dict[str, Any], summary: str) -> int | None:
    if isinstance(payload.get("failure_line"), int):
        return int(payload["failure_line"])
    if isinstance(payload.get("mismatch_line"), int):
        return int(payload["mismatch_line"])
    text = f"{payload.get('error', '')} {payload.get('tool_result', '')} {summary}"
    m = _LINE_NO_RE.search(text)
    return int(m.group(1)) if m else None


def _compute_step_input_digest(step_id: str, events: list[PersistedRunEvent]) -> str:
    """为步骤构造稳定输入摘要（供 S4-T5 离线回放分歧检测）。"""
    canon: list[dict[str, Any]] = []
    for e in events:
        p = e.payload or {}
        if p.get("input_digest"):
            return str(p["input_digest"])
        canon.append(
            {
                "event_type": e.event_type,
                "model_tier": e.model_tier,
                "retrieved_files": sorted(list(p.get("retrieved_files") or [])),
                "tool_name": str(p.get("tool_name") or ""),
                "args_summary": str(p.get("args_summary") or ""),
                "input_snapshot": p.get("input_snapshot") or {},
            }
        )
    raw = json.dumps({"step_id": step_id, "events": canon}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_trace_view(
    store: RunEventStore,
    run_id: str,
    *,
    settings: Settings | None = None,
) -> RunTraceView:
    """
    按步骤聚合指定 ``run_id`` 的可观测轨迹视图，并与标量指标汇总执行精确对账。
    """
    rec = store.get_run(run_id)
    if rec is None:
        raise KeyError(f"run not found: {run_id}")
    events = store.list_events(run_id)
    metrics = store.summarize_run_metrics(run_id)

    grouped: dict[str, list[PersistedRunEvent]] = {}
    order: list[str] = []
    for ev in events:
        sid = ev.step_id or f"seq_{ev.seq}"
        if sid not in grouped:
            grouped[sid] = []
            order.append(sid)
        grouped[sid].append(ev)

    steps: list[TraceStepView] = []
    for sid in order:
        evs = grouped[sid]
        seqs = [e.seq for e in evs]
        tier = ""
        mname = ""
        retrieved: list[str] = []
        ctx_dec: list[str] = []
        tcalls: list[dict[str, Any]] = []
        tresults: list[str] = []
        fail_line: int | None = None
        retry_reason = ""
        ver_state = ""
        model_resp = ""
        sources: set[str] = set()

        for e in evs:
            if e.model_tier:
                tier = e.model_tier
            if e.model_name:
                mname = e.model_name
            if e.price_source and e.price_source != "unknown":
                sources.add(e.price_source)
            p = _sanitize_for_export(e.payload or {}, settings=settings)
            if isinstance(p, dict):
                for rf in p.get("retrieved_files") or []:
                    s_rf = str(rf)
                    if s_rf and s_rf not in retrieved:
                        retrieved.append(s_rf)
                for cd in p.get("context_decisions") or []:
                    ctx_dec.append(str(cd))
                if p.get("context_decision"):
                    ctx_dec.append(str(p["context_decision"]))
                if p.get("tool_name"):
                    tcalls.append(
                        {
                            "tool_name": str(p["tool_name"]),
                            "args_summary": str(p.get("args_summary") or ""),
                            "ok": p.get("ok", True),
                        }
                    )
                if p.get("tool_result") is not None:
                    tresults.append(str(p["tool_result"])[:300])
                if p.get("model_response") is not None:
                    model_resp = str(p["model_response"])[:300]
                if p.get("retry_reason"):
                    retry_reason = str(p["retry_reason"])
                if p.get("verification_state"):
                    ver_state = str(p["verification_state"])
                ln = _extract_failure_line(p, e.summary_redacted)
                if ln is not None and fail_line is None:
                    fail_line = ln

        steps.append(
            TraceStepView(
                step_id=sid,
                seq_range=(min(seqs), max(seqs)),
                model_tier=tier,
                model_name=mname,
                retrieved_files=retrieved,
                context_decisions=ctx_dec,
                tool_calls=tcalls,
                edit_failure_line=fail_line,
                retry_reason=retry_reason,
                verification_state=ver_state,
                duration_ms=round(sum(e.duration_ms for e in evs), 4),
                cost_cny=round(sum(e.cost_cny for e in evs), 6),
                tokens_in=sum(e.tokens_in for e in evs),
                tokens_out=sum(e.tokens_out for e in evs),
                price_sources=sorted(sources),
                input_digest=_compute_step_input_digest(sid, evs),
                model_response_summary=model_resp,
                tool_results_summary=tresults,
                event_types=[e.event_type for e in evs],
            )
        )

    sum_dur = round(sum(s.duration_ms for s in steps), 4)
    sum_cost = round(sum(s.cost_cny for s in steps), 6)
    sum_tin = sum(s.tokens_in for s in steps)
    sum_tout = sum(s.tokens_out for s in steps)

    reconciled = (
        abs(sum_dur - metrics.total_duration_ms) <= 1e-3
        and abs(sum_cost - metrics.total_cost_cny) <= 1e-6
        and sum_tin == metrics.total_tokens_in
        and sum_tout == metrics.total_tokens_out
    )

    return RunTraceView(
        run_id=run_id,
        thread_id=str(rec.get("thread_id") or ""),
        status=str(rec.get("status") or "unknown"),
        verification_state=str(rec.get("verification_state") or "unverified"),
        steps=steps,
        total_duration_ms=sum_dur,
        total_cost_cny=sum_cost,
        total_tokens_in=sum_tin,
        total_tokens_out=sum_tout,
        cost_by_price_source=metrics.cost_by_price_source,
        metrics_reconciled=reconciled,
    )


def export_redacted_trace(
    store: RunEventStore,
    run_id: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    导出彻底脱敏的轨迹 JSON 字典（无原图 Base64、无密钥、无私有正文）。
    """
    view = build_trace_view(store, run_id, settings=settings)
    return _sanitize_for_export(view.to_dict(), settings=settings)
