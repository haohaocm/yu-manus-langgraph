"""
PLAN-CLF C3：统一入口 —— rules / llm / hybrid。

hybrid：规则高置信直接定案；低置信再短调 LLM（失败回退规则）。
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from app.classify.llm_clf import classify_plan_need_llm
from app.classify.rules import classify_plan_need_rules
from app.classify.verdict import PlanNeedVerdict
from app.config import Settings, get_settings


def classify_plan_need(
    user_message: str,
    *,
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    mode: str | None = None,
) -> PlanNeedVerdict:
    """
    按 ``PLAN_CLF_MODE``（或显式 mode）分流判定是否 need_plan。

    - rules：仅规则
    - llm：仅短调用（无 model 则回退规则）
    - hybrid（默认）：高置信用规则，否则 LLM
    """
    s = settings or get_settings()
    m = (mode or getattr(s, "plan_clf_mode", None) or "hybrid").strip().lower()
    text = user_message or ""

    if m == "rules":
        return classify_plan_need_rules(text)

    if m == "llm":
        if model is None:
            return classify_plan_need_rules(text)
        return classify_plan_need_llm(text, model)

    # hybrid（及未知 mode 的安全默认）
    rules_v = classify_plan_need_rules(text)
    if rules_v.confidence == "high":
        return rules_v
    if model is None:
        return rules_v
    return classify_plan_need_llm(text, model)
