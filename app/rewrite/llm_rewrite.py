"""
QUERY-REWRITE：短调用 LLM，把口语任务整理成清晰可读文本。

解析失败或异常时回退原文，保证入口整理不拖垮主图。
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.rewrite.result import RewriteResult

_REWRITE_SYSTEM = """You tidy a user task for a coding agent. Do NOT make a multi-step plan.
Reply with ONLY a JSON object, no markdown:
{
  "rewritten_text": "clear task in the user's language; keep paths, APIs, identifiers",
  "need_clarify": false,
  "clarify_question": null
}
Rules:
- rewritten_text must preserve intent and constraints; remove filler words.
- Set need_clarify=true only if a critical slot is missing (e.g. which file to delete).
- clarify_question: one short question if need_clarify, else null.
- Do not translate away English code names into Chinese or vice versa.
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


def _fallback_original(text: str, *, reason: str, signals: tuple[str, ...]) -> RewriteResult:
    """LLM 失败时保守回退原文。"""
    return RewriteResult(
        rewritten_text=text,
        need_clarify=False,
        clarify_question=None,
        confidence="low",
        source="llm",
        reason=reason,
        signals=signals,
    )


def rewrite_query_llm(user_message: str, model: BaseChatModel) -> RewriteResult:
    """
    调用 LLM 整理提问；失败则 ``rewritten_text`` 回退为 strip 后原文。

    成功解析时 source=llm、confidence=high。
    """
    text = (user_message or "").strip()
    if not text:
        return RewriteResult(
            rewritten_text="",
            need_clarify=False,
            clarify_question=None,
            confidence="high",
            source="skip",
            reason="empty",
            signals=("empty",),
        )

    try:
        ai = model.invoke(
            [
                SystemMessage(content=_REWRITE_SYSTEM),
                HumanMessage(content=f"User request:\n{text}"),
            ]
        )
        content = getattr(ai, "content", None)
        if not isinstance(content, str):
            content = str(content or "")
        obj = _extract_json_object(content)
        if obj is None or "rewritten_text" not in obj:
            return _fallback_original(
                text,
                reason="llm_parse_fail_fallback_original",
                signals=("llm_parse_fail",),
            )

        rewritten = str(obj.get("rewritten_text") or "").strip() or text
        need_raw = obj.get("need_clarify", False)
        if isinstance(need_raw, str):
            need_clarify = need_raw.strip().lower() in {"1", "true", "yes", "y"}
        else:
            need_clarify = bool(need_raw)
        q = obj.get("clarify_question")
        clarify_question = None
        if q is not None:
            qs = str(q).strip()
            clarify_question = qs or None
        if not need_clarify:
            clarify_question = None

        return RewriteResult(
            rewritten_text=rewritten,
            need_clarify=need_clarify,
            clarify_question=clarify_question,
            confidence="high",
            source="llm",
            reason="llm_rewrite",
            signals=("llm",),
        )
    except Exception as exc:  # noqa: BLE001 — 整理失败不得阻断主图
        err = str(exc).replace("\n", " ")[:80]
        return _fallback_original(
            text,
            reason=f"llm_error_fallback_original:{err}",
            signals=("llm_error",),
        )
