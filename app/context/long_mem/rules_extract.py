"""用短调用 LLM 从用户话中抽取「规则条文」（JSON）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

_EXTRACT_SYSTEM = """You extract durable PROJECT RULES for a coding agent from the user message.
Reply with ONLY a JSON object, no markdown:
{
  "rules": ["short imperative rule 1", "..."],
  "only_remember": true
}
Rules:
- rules: 0+ items; each is ONE durable coding/project constraint (not chat fluff, not secrets).
- Prefer the user's language for rule text.
- only_remember=true if the user ONLY wants to save rules and has no other coding task in this message.
- only_remember=false if they also ask to edit/search/run/implement something else.
- If nothing durable to remember, return {"rules":[], "only_remember": false}.
"""


@dataclass(frozen=True)
class RuleExtractResult:
    """LLM 抽取结果。"""

    rules: tuple[str, ...]
    only_remember: bool
    raw_ok: bool
    reason: str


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


def extract_rules_with_llm(
    user_text: str,
    model: BaseChatModel,
) -> RuleExtractResult:
    """
    短调用抽取规则列表。

    解析失败返回空 rules（调用方应放弃写入，继续正常图）。
    """
    text = (user_text or "").strip()
    if not text:
        return RuleExtractResult((), False, False, "empty")
    try:
        msg = model.invoke(
            [
                SystemMessage(content=_EXTRACT_SYSTEM),
                HumanMessage(content=text),
            ]
        )
        content = getattr(msg, "content", None)
        body = content if isinstance(content, str) else str(content or "")
    except Exception as exc:  # noqa: BLE001 — 入口快路径不可拖垮主图
        return RuleExtractResult((), False, False, f"llm_error:{type(exc).__name__}")

    obj = _extract_json_object(body)
    if not obj:
        return RuleExtractResult((), False, False, "bad_json")

    raw_rules = obj.get("rules") or []
    if not isinstance(raw_rules, list):
        return RuleExtractResult((), False, False, "rules_not_list")
    cleaned: list[str] = []
    for item in raw_rules:
        s = str(item or "").strip()
        if not s:
            continue
        # 单条长度帽，防模型灌水
        if len(s) > 300:
            s = s[:299] + "…"
        cleaned.append(s)
        if len(cleaned) >= 8:
            break

    only = bool(obj.get("only_remember"))
    return RuleExtractResult(
        rules=tuple(cleaned),
        only_remember=only,
        raw_ok=True,
        reason="ok",
    )
