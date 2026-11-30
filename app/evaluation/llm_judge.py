"""
可选 LLM 二元裁判：仅输出 pass/fail + 一句理由（V8）。

默认关闭；由 evaluate 在 acceptance.type=llm_judge 且总开关打开时调用。
"""

from __future__ import annotations

import json
import re

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.evaluation.evaluate import EvalResult

_JUDGE_SYSTEM = """
You are a binary evaluator for an agent tool result.
Reply with EXACTLY one line in this format:
PASS: <one short reason>
or
FAIL: <one short reason>
No markdown, no extra lines.
""".strip()


def parse_llm_judge_output(text: str) -> EvalResult:
    """
    解析模型裁判输出为 EvalResult。

    支持：``PASS:/FAIL:`` 行首；或 JSON ``{"passed":bool,"reason":str}``。
    无法解析 → 视为失败。
    """
    raw = (text or "").strip()
    if not raw:
        return EvalResult(False, "llm_judge empty output", rule="llm_judge")

    # JSON 优先（整段或首个 {...}）
    try:
        blob = raw
        if not blob.startswith("{"):
            m = re.search(r"\{[^{}]+\}", blob)
            if m:
                blob = m.group(0)
        if blob.startswith("{"):
            data = json.loads(blob)
            if isinstance(data, dict) and "passed" in data:
                return EvalResult(
                    bool(data.get("passed")),
                    str(data.get("reason") or data.get("message") or "llm_judge").strip()
                    or "llm_judge",
                    rule="llm_judge",
                    evidence=raw[:200],
                )
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    first = raw.splitlines()[0].strip()
    upper = first.upper()
    if upper.startswith("PASS:") or upper.startswith("PASS "):
        reason = first.split(":", 1)[-1].strip() if ":" in first else "pass"
        return EvalResult(True, reason or "pass", rule="llm_judge", evidence=raw[:200])
    if upper.startswith("FAIL:") or upper.startswith("FAIL "):
        reason = first.split(":", 1)[-1].strip() if ":" in first else "fail"
        return EvalResult(False, reason or "fail", rule="llm_judge", evidence=raw[:200])
    if upper in {"PASS", "PASSED", "OK", "TRUE"}:
        return EvalResult(True, "pass", rule="llm_judge", evidence=raw[:200])
    if upper in {"FAIL", "FAILED", "FALSE"}:
        return EvalResult(False, "fail", rule="llm_judge", evidence=raw[:200])

    return EvalResult(
        False,
        f"llm_judge unparseable: {first[:120]}",
        rule="llm_judge",
        evidence=raw[:200],
    )


def run_llm_judge(
    *,
    llm: BaseChatModel,
    tool_name: str,
    content: str,
    criteria: str = "",
    step_hint: str = "",
) -> EvalResult:
    """
    调用模型对工具结果做二元裁判。

    ``criteria`` 来自 acceptance 的可选说明（如期望摘要）。
    """
    human = (
        f"Tool: {tool_name}\n"
        f"Plan step hint: {step_hint or '(none)'}\n"
        f"Acceptance criteria: {criteria or '(judge if tool result looks successful for the step)'}\n"
        f"Tool result (truncated):\n{(content or '')[:2000]}\n"
    )
    try:
        ai = llm.invoke(
            [
                SystemMessage(content=_JUDGE_SYSTEM),
                HumanMessage(content=human),
            ]
        )
        text = ai.content if isinstance(ai.content, str) else str(ai.content or "")
        return parse_llm_judge_output(text)
    except Exception as exc:  # noqa: BLE001 — 裁判失败不当成通过
        return EvalResult(
            False,
            f"llm_judge error: {type(exc).__name__}: {exc}",
            rule="llm_judge",
        )
