"""从对话 messages / state 中提取与 plan、分类相关的用户任务文本。"""

from __future__ import annotations


def first_user_text(messages: list) -> str:
    """
    从图 messages 取首条真实用户问题。

    跳过 next-step 提示、以及以 Current task plan 开头的注入块。
    """
    from app.prompts import NEXT_STEP_PROMPT

    for msg in messages:
        content = getattr(msg, "content", None)
        if content is None:
            continue
        type_name = type(msg).__name__
        if type_name != "HumanMessage" and not getattr(msg, "type", "") == "human":
            continue
        text = str(content).strip()
        if not text or text == NEXT_STEP_PROMPT or text.startswith("Current task plan"):
            continue
        return text
    return ""


def effective_user_task(state: dict) -> str:
    """
    取下游应阅读的有效任务文本：优先 query_rewrite_text，否则首条用户原文。

    供 plan_clf / plan 等节点在 QUERY-REWRITE 之后使用。
    """
    rewritten = str(state.get("query_rewrite_text") or "").strip()
    if rewritten:
        return rewritten
    return first_user_text(list(state.get("messages") or []))
