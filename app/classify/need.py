"""对外布尔 API：是否需要显式 plan 节点。"""

from __future__ import annotations

from app.classify.hybrid import classify_plan_need
from app.classify.rules import classify_plan_need_rules


def need_plan(user_message: str) -> bool:
    """
    无模型时的布尔分流（评测/同步调用）：走 hybrid 且 model=None
    → 高置信用规则，模糊带用规则 lean。

    图上完整 hybrid（可调 LLM）见 ``make_plan_clf_node``。
    """
    return classify_plan_need(user_message, model=None).need_plan


def need_plan_rules_only(user_message: str) -> bool:
    """强制仅规则（单测对照）。"""
    return classify_plan_need_rules(user_message).need_plan
