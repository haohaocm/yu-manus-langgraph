"""
QUERY-REWRITE：统一入口 —— 归一化 + 规则高置信定案，否则短调 LLM。
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from app.rewrite.llm_rewrite import rewrite_query_llm
from app.rewrite.normalize import normalize_query
from app.rewrite.result import RewriteResult
from app.rewrite.rules import rewrite_query_rules


def rewrite_query(
    user_message: str,
    *,
    model: BaseChatModel | None = None,
) -> RewriteResult:
    """
    分层整理用户提问：归一化 → 规则（skip/澄清）→ 必要时 LLM。

    LLM 入参使用归一化后文本；无 model 且低置信时返回规则占位，不抛错。
    """
    rules_v = rewrite_query_rules(user_message)
    if rules_v.confidence == "high":
        return rules_v
    if model is None:
        return rules_v
    # 交给 LLM 的是归一化文本，避免口语填料浪费上下文
    normalized = normalize_query(user_message)
    return rewrite_query_llm(normalized or (user_message or "").strip(), model)
