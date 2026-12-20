"""REASON-TASK T1：按类型拼 policy，并接入 reason 节点。"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import SimpleChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings, get_settings
from app.graph.nodes import make_reason_node
from app.prompts import is_reason_control_human
from app.reason_task.prompt import build_reason_policy_prompt
from app.tools.local_tools import terminate


class _CaptureScriptedModel(SimpleChatModel):
    """假模型：记下 invoke 消息后返回固定回复。"""

    last_messages: list = []

    def __init__(self, responses: list[AIMessage], **kwargs: Any):
        super().__init__(**kwargs)
        object.__setattr__(self, "_responses", list(responses))

    @property
    def _llm_type(self) -> str:
        return "capture-scripted"

    def _call(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> str:
        return str(self._responses[0].content if self._responses else "")

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        type(self).last_messages = list(messages)
        msg = self._responses.pop(0) if self._responses else AIMessage(content="ok")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: list, **kwargs: Any):
        return self


def test_policy_qa_and_edit_differ():
    """不同类型 policy 文案不同，且带 type= 标记。"""
    qa = build_reason_policy_prompt("qa", settings=Settings(reason_task_policy_enabled=True))
    edit = build_reason_policy_prompt("edit", settings=Settings(reason_task_policy_enabled=True))
    assert "[reason_policy] type=qa" in qa
    assert "Do not write or edit" in qa
    assert "[reason_policy] type=edit" in edit
    assert "Read or search" in edit
    assert qa != edit


def test_policy_disabled_returns_empty():
    """开关关闭 → 空串。"""
    text = build_reason_policy_prompt(
        "qa", settings=Settings(reason_task_policy_enabled=False)
    )
    assert text == ""


def test_policy_unknown_falls_back_general():
    """非法类型按 general。"""
    text = build_reason_policy_prompt(
        "not-a-type", settings=Settings(reason_task_policy_enabled=True)
    )
    assert "[reason_policy] type=general" in text


def test_reason_policy_is_control_human():
    """policy 块不当作用户原问。"""
    assert is_reason_control_human("[reason_policy] type=qa\nAnswer directly")


def _reason_state(task_type: str) -> dict:
    return {
        "messages": [HumanMessage(content="请解释 checkpoint")],
        "step": 0,
        "max_steps": 5,
        "step_logs": [],
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "rolling_summary": "",
        "summary_through_turn": -1,
        "summary_pending_rules": "",
        "summary_pending_turn_count": 0,
        "task_type": task_type,
        "query_rewrite_text": "请解释 checkpoint",
    }


def test_reason_injects_qa_policy(monkeypatch):
    """reason 末尾 Human 含 qa policy。"""
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("REASON_TASK_POLICY_ENABLED", "true")
    get_settings.cache_clear()
    try:
        _CaptureScriptedModel.last_messages = []
        model = _CaptureScriptedModel(responses=[AIMessage(content="checkpoint is ...")])
        reason = make_reason_node(model, [terminate])
        reason(_reason_state("qa"))
        tails = [
            str(m.content)
            for m in _CaptureScriptedModel.last_messages
            if isinstance(m, HumanMessage)
        ]
        assert any("[reason_policy] type=qa" in h for h in tails)
    finally:
        get_settings.cache_clear()


def test_reason_injects_edit_policy(monkeypatch):
    """reason 末尾 Human 含 edit policy。"""
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("REASON_TASK_POLICY_ENABLED", "true")
    get_settings.cache_clear()
    try:
        _CaptureScriptedModel.last_messages = []
        model = _CaptureScriptedModel(responses=[AIMessage(content="will edit")])
        reason = make_reason_node(model, [terminate])
        reason(_reason_state("edit"))
        tails = [
            str(m.content)
            for m in _CaptureScriptedModel.last_messages
            if isinstance(m, HumanMessage)
        ]
        assert any("[reason_policy] type=edit" in h for h in tails)
    finally:
        get_settings.cache_clear()


def test_reason_policy_switch_off(monkeypatch):
    """开关关闭时 reason 不注入 policy。"""
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("REASON_TASK_POLICY_ENABLED", "false")
    get_settings.cache_clear()
    try:
        _CaptureScriptedModel.last_messages = []
        model = _CaptureScriptedModel(responses=[AIMessage(content="ok")])
        reason = make_reason_node(model, [terminate])
        reason(_reason_state("qa"))
        tails = [
            str(m.content)
            for m in _CaptureScriptedModel.last_messages
            if isinstance(m, HumanMessage)
        ]
        assert tails
        assert all("[reason_policy]" not in h for h in tails)
    finally:
        get_settings.cache_clear()
