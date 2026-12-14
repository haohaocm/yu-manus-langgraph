"""结束节点：用短调用 LLM 抽取用户偏好（非项目规则）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

_EXTRACT_SYSTEM = """You extract durable USER PREFERENCES for a coding agent (not project coding rules).
Reply with ONLY a JSON object, no markdown:
{
  "preferences": ["short preference 1", "..."]
}
What counts as preference:
- communication style (concise, Chinese replies, no emoji, …)
- toolchain habits (prefer pnpm, pytest, …) when framed as personal habit
- recurring personal constraints the user stated about how they want help
Do NOT include:
- one-off task details, file paths for this task, secrets
- project architecture rules that belong in agent.md
- session control instructions (terminate, stop, end the task, outcome=success)
If nothing durable, return {"preferences": []}.
Prefer the user's language.
"""


@dataclass(frozen=True)
class PrefExtractResult:
    """偏好抽取结果。"""

    preferences: tuple[str, ...]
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


def extract_preferences_with_llm(
    *,
    user_text: str,
    assistant_text: str = "",
    model: BaseChatModel,
) -> PrefExtractResult:
    """
    从本轮用户话与可选助手总结中抽取偏好。

    失败或空列表时调用方不写盘。
    """
    user = (user_text or "").strip()
    asst = (assistant_text or "").strip()
    if not user and not asst:
        return PrefExtractResult((), False, "empty")

    blob = f"User:\n{user}\n\nAssistant summary (optional):\n{asst[:1500]}"
    try:
        msg = model.invoke(
            [
                SystemMessage(content=_EXTRACT_SYSTEM),
                HumanMessage(content=blob),
            ]
        )
        content = getattr(msg, "content", None)
        body = content if isinstance(content, str) else str(content or "")
    except Exception as exc:  # noqa: BLE001
        return PrefExtractResult((), False, f"llm_error:{type(exc).__name__}")

    obj = _extract_json_object(body)
    if not obj:
        return PrefExtractResult((), False, "bad_json")
    raw = obj.get("preferences") or []
    if not isinstance(raw, list):
        return PrefExtractResult((), False, "prefs_not_list")

    cleaned: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if not s:
            continue
        if len(s) > 240:
            s = s[:239] + "…"
        cleaned.append(s)
        if len(cleaned) >= 8:
            break
    return PrefExtractResult(tuple(cleaned), True, "ok")
