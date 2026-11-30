"""
PLAN-CLF C2：短调用 LLM 二分类（是否需要显式 plan）。

失败或无法解析时回退规则引擎，保证路由永不因分类调用而崩。
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.classify.rules import classify_plan_need_rules
from app.classify.verdict import PlanNeedVerdict

_CLF_SYSTEM = """You classify whether a user request needs an explicit multi-step plan before acting.
Reply with ONLY a JSON object, no markdown:
{"need_plan": true or false, "reason": "short English or Chinese"}
need_plan=true: coding, multi-file changes, implement/fix/refactor, write files, run shells as part of a task.
need_plan=false: chitchat, pure Q&A/explanation, translation, trivia/math, review-only questions with no ask to change code.
"""


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出中取出第一个 JSON 对象。"""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def classify_plan_need_llm(
    user_message: str,
    model: BaseChatModel,
) -> PlanNeedVerdict:
    """
    调用 LLM 判断是否 need_plan；解析失败或异常时回退 ``classify_plan_need_rules``。

    置信度：成功解析为 high（模型定案）；回退规则时沿用规则的 confidence。
    """
    text = (user_message or "").strip()
    if not text:
        return classify_plan_need_rules(text)

    try:
        ai = model.invoke(
            [
                SystemMessage(content=_CLF_SYSTEM),
                HumanMessage(content=f"User request:\n{text}"),
            ]
        )
        content = getattr(ai, "content", None)
        if not isinstance(content, str):
            content = str(content or "")
        obj = _extract_json_object(content)
        if obj is None or "need_plan" not in obj:
            fallback = classify_plan_need_rules(text)
            return PlanNeedVerdict(
                need_plan=fallback.need_plan,
                confidence=fallback.confidence,
                reason=f"llm_parse_fail_fallback:{fallback.reason}",
                signals=fallback.signals + ("llm_parse_fail",),
                source="rules",
            )
        need = obj.get("need_plan")
        if isinstance(need, str):
            need = need.strip().lower() in {"1", "true", "yes", "y"}
        else:
            need = bool(need)
        reason = str(obj.get("reason") or "llm_classify").strip()[:200]
        return PlanNeedVerdict(
            need_plan=need,
            confidence="high",
            reason=reason or "llm_classify",
            signals=("llm",),
            source="llm",
        )
    except Exception as exc:  # noqa: BLE001 — 分类失败不得阻断主图
        fallback = classify_plan_need_rules(text)
        err = str(exc).replace("\n", " ")[:80]
        return PlanNeedVerdict(
            need_plan=fallback.need_plan,
            confidence=fallback.confidence,
            reason=f"llm_error_fallback:{fallback.reason}:{err}",
            signals=fallback.signals + ("llm_error",),
            source="rules",
        )
