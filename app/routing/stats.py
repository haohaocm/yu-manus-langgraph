"""调用统计器：用 LangChain callback 记录每次模型调用的耗时、token 明细与人民币花费。"""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from app.pricing import estimate_cost_cny


@dataclass
class CallRecord:
    """单次模型调用记录（耗时为纯模型调用时间，不含工具执行）。"""

    node: str
    tier: str
    profile: str
    model: str
    latency_s: float
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_cny: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典（写报告用）。"""
        return asdict(self)


def _int(value: Any) -> int:
    """容错转 int：None / 非数字记 0。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _usage_from_result(response: LLMResult) -> dict[str, int]:
    """
    从 ``LLMResult`` 取 token 明细：优先消息上的 ``usage_metadata``，
    退回 ``llm_output.token_usage``（OpenAI 原始字段）。
    """
    for gens in response.generations or []:
        for gen in gens:
            usage = getattr(getattr(gen, "message", None), "usage_metadata", None)
            if usage:
                in_d = usage.get("input_token_details") or {}
                out_d = usage.get("output_token_details") or {}
                return {
                    "input": _int(usage.get("input_tokens")),
                    "cached": _int(in_d.get("cache_read")),
                    "output": _int(usage.get("output_tokens")),
                    "reasoning": _int(out_d.get("reasoning")),
                }
    tu = (response.llm_output or {}).get("token_usage") or {}
    return {
        "input": _int(tu.get("prompt_tokens")),
        "cached": _int((tu.get("prompt_tokens_details") or {}).get("cached_tokens")),
        "output": _int(tu.get("completion_tokens")),
        "reasoning": _int((tu.get("completion_tokens_details") or {}).get("reasoning_tokens")),
    }


class CallStatsHandler(BaseCallbackHandler):
    """
    挂在模型对象上的回调：每次调用开始记时间，结束时生成一条 :class:`CallRecord`。

    一个 handler 对应一个「节点 + 档位 + 档案」，可被多次调用（含 bind_tools、流式）；
    按 ``run_id`` 配对开始 / 结束，线程安全。``records`` 可由多个 handler 共享同一列表。
    """

    def __init__(
        self,
        *,
        node: str,
        tier: str,
        profile: str,
        model: str,
        records: list[CallRecord] | None = None,
    ) -> None:
        self.node = node
        self.tier = tier
        self.profile = profile
        self.model = model
        self.records: list[CallRecord] = records if records is not None else []
        self._starts: dict[UUID, float] = {}
        self._lock = threading.Lock()

    def _mark_start(self, run_id: UUID) -> None:
        """记录一次调用的开始时间。"""
        with self._lock:
            self._starts[run_id] = time.perf_counter()

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: UUID, **kwargs: Any) -> None:
        """Chat 模型调用开始（ChatOpenAI 走这里）。"""
        self._mark_start(run_id)

    def on_llm_start(self, serialized: Any, prompts: Any, *, run_id: UUID, **kwargs: Any) -> None:
        """纯文本 LLM 调用开始（兼容非 chat 模型）。"""
        self._mark_start(run_id)

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        """调用结束：算耗时、取 token 明细、估花费，追加一条记录。"""
        end = time.perf_counter()
        with self._lock:
            start = self._starts.pop(run_id, end)
        u = _usage_from_result(response)
        cost = estimate_cost_cny(
            model=self.model,
            llm_profile=self.profile,
            input_tokens=u["input"],
            cached_input_tokens=u["cached"],
            output_tokens=u["output"],
        )
        record = CallRecord(
            node=self.node,
            tier=self.tier,
            profile=self.profile,
            model=self.model,
            latency_s=round(end - start, 3),
            input_tokens=u["input"],
            cached_input_tokens=u["cached"],
            output_tokens=u["output"],
            reasoning_tokens=u["reasoning"],
            cost_cny=cost["total_cny"] if cost else None,
        )
        with self._lock:
            self.records.append(record)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        """调用失败：丢弃开始时间，避免泄漏。"""
        with self._lock:
            self._starts.pop(run_id, None)


def summarize_records(records: list[CallRecord]) -> dict[str, Any]:
    """按总计与按档位汇总调用次数、耗时、token 与花费（花费未知的调用不计入金额）。"""

    def _agg(rs: list[CallRecord]) -> dict[str, Any]:
        return {
            "calls": len(rs),
            "latency_s": round(sum(r.latency_s for r in rs), 3),
            "input_tokens": sum(r.input_tokens for r in rs),
            "cached_input_tokens": sum(r.cached_input_tokens for r in rs),
            "output_tokens": sum(r.output_tokens for r in rs),
            "reasoning_tokens": sum(r.reasoning_tokens for r in rs),
            "cost_cny": round(sum(r.cost_cny or 0.0 for r in rs), 6),
        }

    by_tier = {t: _agg([r for r in records if r.tier == t]) for t in sorted({r.tier for r in records})}
    return {"total": _agg(records), "by_tier": by_tier}
