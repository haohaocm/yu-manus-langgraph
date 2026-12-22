"""
GATE-TRIGGER T0：任务类型混合分类 —— 规则先判，拿不准再问本地小模型。

- ``classify_task_type_llm``：短调用小模型判类型，失败回退规则；
- ``classify_task_type_hybrid``：按 ``TASK_CLF_MODE``（hybrid / rules / llm）分流的统一入口。

防误拦：``qa`` / ``explore`` 会收紧写工具，模型判只读类但把握不足、或规则已见强改码词时，
改按 ``general``（工具全开），宁可多开工具也不把改码任务拦死。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.config import Settings, get_settings
from app.reason_task.clf import classify_task_type
from app.reason_task.types import TaskType, TaskTypeVerdict

_READONLY_KINDS = frozenset({TaskType.QA, TaskType.EXPLORE})

_CLF_SYSTEM = """你是任务类型分类器。读用户请求，判断这一轮主要要做什么，只输出一个 JSON 对象，不要其它文字：
{"task_type": "edit|qa|explore|general", "confidence": "high|low", "reason": "一句话理由"}
- edit：要改动工作区——新增/修改/删除代码或文件、实现功能、修 bug、重命名、写测试、改配置或文档。
- qa：只要回答或解释——概念问答、讲解原理、翻译、寒暄，不需要改文件。
- explore：只读查看代码——找定义、搜用法、列目录、梳理调用关系，明确不改文件。
- general：都不像，或无法判断。
请求里只要有改动工作区的要求，就判 edit（即使同时要求补充说明或解释）。没把握时 confidence 填 low。"""


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出中取出第一个 JSON 对象（容忍 ```json 代码块与前后杂字）。"""
    m = re.search(r"\{[\s\S]*\}", str(text or ""))
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _fallback(rules_v: TaskTypeVerdict, tag: str) -> TaskTypeVerdict:
    """模型不可用时回退规则结论，原因与信号里标出回退来由。"""
    return TaskTypeVerdict(
        rules_v.task_type,
        reason=f"{tag}_fallback:{rules_v.reason}",
        source="rules",
        signals=rules_v.signals + (tag,),
        confidence=rules_v.confidence,
    )


def classify_task_type_llm(
    user_message: str,
    model: BaseChatModel | None,
    *,
    rules_verdict: TaskTypeVerdict | None = None,
) -> TaskTypeVerdict:
    """
    调小模型判定任务类型；模型缺失 / 报错 / 输出不可解析时回退规则结论。

    ``rules_verdict``：已算好的规则结论（省一次规则计算，并用于防误拦判断）。
    """
    text = (user_message or "").strip()
    rules_v = rules_verdict or classify_task_type(text)
    if model is None or not text:
        return _fallback(rules_v, "llm_unavailable")
    try:
        reply = model.invoke(
            [SystemMessage(content=_CLF_SYSTEM), HumanMessage(content=f"用户请求：\n{text}")]
        )
    except Exception:  # noqa: BLE001 — 分类失败不得阻断主图
        return _fallback(rules_v, "llm_error")
    content = reply.content if isinstance(reply.content, str) else str(reply.content)
    obj = _extract_json_object(content)
    raw_type = str((obj or {}).get("task_type") or "").strip().lower()
    if raw_type not in {t.value for t in TaskType}:
        return _fallback(rules_v, "llm_parse_fail")

    kind = TaskType(raw_type)
    conf = "low" if str(obj.get("confidence") or "").strip().lower() == "low" else "high"
    reason = str(obj.get("reason") or "llm_classify").strip()[:200]
    signals: tuple[str, ...] = ("llm",)
    if kind in _READONLY_KINDS and (conf == "low" or "edit_strong" in rules_v.signals):
        signals += (f"readonly_guard:{kind.value}",)
        kind = TaskType.GENERAL
        reason = f"readonly_guard:{reason}"
    return TaskTypeVerdict(kind, reason=reason, source="llm", signals=signals, confidence=conf)


def classify_task_type_hybrid(
    user_message: str,
    *,
    model_factory: Callable[[], BaseChatModel | None] | None = None,
    settings: Settings | None = None,
    mode: str | None = None,
) -> TaskTypeVerdict:
    """
    按 ``TASK_CLF_MODE``（或显式 ``mode``）分流判定任务类型。

    - rules：仅规则（单测默认）；
    - llm：总是问小模型（失败回退规则）；
    - hybrid（默认）：规则高置信直接定案，低置信才问小模型。

    ``model_factory`` 懒取模型：只在真要调模型时才建，规则定案的题不建模型。
    """
    s = settings or get_settings()
    m = (mode or getattr(s, "task_clf_mode", None) or "hybrid").strip().lower()
    rules_v = classify_task_type(user_message)
    if m == "rules":
        return rules_v
    if m != "llm" and rules_v.confidence == "high":
        return rules_v
    try:
        model = model_factory() if model_factory else None
    except Exception:  # noqa: BLE001 — 建不出模型就退回规则
        model = None
    return classify_task_type_llm(user_message, model, rules_verdict=rules_v)
