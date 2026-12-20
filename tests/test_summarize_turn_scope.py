"""SUMMARIZE-TURN-SCOPE：续聊时 summarize 只看本轮问题与本轮工具结果。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.graph.nodes import (
    _current_turn_messages,
    _first_user_question,
    _tool_results_digest,
    make_summarize_node,
)
from app.prompts import NEXT_STEP_PROMPT, SUMMARIZE_PROMPT

README_BODY = "README_BODY_MARKER # yu-manus-langgraph"
ENV_DENY = "error: hard_deny: read_file: read path denied (sensitive file name '.env')"


def _two_turn_history() -> list:
    """构造两轮历史：上一轮读 README 成功，本轮读 .env 被硬拒。"""
    return [
        HumanMessage(content="你好"),
        AIMessage(content="您好！"),
        HumanMessage(content="请读取 README.md 前 20 行并概括"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file", "args": {"path": "README.md"}, "id": "c1"}],
        ),
        ToolMessage(content=README_BODY, tool_call_id="c1", name="read_file"),
        AIMessage(content="README 主要介绍了项目。"),
        HumanMessage(content="请读取 .env 的内容"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file", "args": {"path": ".env"}, "id": "c2"}],
        ),
        ToolMessage(content=ENV_DENY, tool_call_id="c2", name="read_file"),
    ]


def test_current_turn_starts_at_last_real_user_message() -> None:
    """本轮切片从最后一条真实用户消息开始，旧轮工具结果不在内。"""
    turn = _current_turn_messages(_two_turn_history())
    assert isinstance(turn[0], HumanMessage)
    assert turn[0].content == "请读取 .env 的内容"
    digest = _tool_results_digest(turn)
    assert "hard_deny" in digest
    assert README_BODY not in digest
    assert _first_user_question(turn) == "请读取 .env 的内容"


def test_reason_control_block_is_not_turn_start() -> None:
    """reason 注入的控制 HumanMessage 不得被当成本轮起点。"""
    history = _two_turn_history()
    history.insert(7, HumanMessage(content=NEXT_STEP_PROMPT))
    history.append(HumanMessage(content="[workspace] abs=C:/ws"))
    turn = _current_turn_messages(history)
    assert turn[0].content == "请读取 .env 的内容"
    assert "hard_deny" in _tool_results_digest(turn)


def test_single_turn_unchanged() -> None:
    """首轮只有一个问题时，切片等于全量。"""
    history = [
        HumanMessage(content="请写文件"),
        ToolMessage(content="ok", tool_call_id="c1", name="write_file"),
    ]
    assert _current_turn_messages(history) == history


def test_no_human_message_falls_back_to_all() -> None:
    """找不到真实用户消息时退回全量，不丢工具结果。"""
    history = [ToolMessage(content="ok", tool_call_id="c1", name="read_file")]
    assert _current_turn_messages(history) == history


def test_summarize_prompt_has_turn_scope_rules() -> None:
    """T1：总结 system prompt 含「只答本轮」与「不主动问候」约束。"""
    assert "Answer only the current user question" in SUMMARIZE_PROMPT
    assert "earlier turns" in SUMMARIZE_PROMPT
    assert "Do not add greetings" in SUMMARIZE_PROMPT


def test_summarize_prompt_excludes_previous_turn() -> None:
    """summarize 实际进模的 prompt 不含上一轮工具结果与会话首句。"""

    class CaptureModel:
        """记录最后一次进模的全部文本。"""

        def __init__(self) -> None:
            self.last_text = ""

        def _capture(self, prompt) -> None:  # noqa: ANN001
            self.last_text = "".join(str(getattr(m, "content", "") or "") for m in prompt)

        def stream(self, prompt):  # noqa: ANN001
            self._capture(prompt)
            yield AIMessage(content="无法读取 .env")

        def invoke(self, prompt):  # noqa: ANN001
            self._capture(prompt)
            return AIMessage(content="无法读取 .env")

    get_settings.cache_clear()
    model = CaptureModel()
    node = make_summarize_node(model)  # type: ignore[arg-type]
    out = node(
        {
            "status": "completed",
            "end_reason": "",
            "step_logs": ["step1 : read_file"],
            "messages": _two_turn_history(),
        }
    )
    assert out["final_answer"] == "无法读取 .env"
    assert "请读取 .env 的内容" in model.last_text
    assert "hard_deny" in model.last_text
    assert README_BODY not in model.last_text
    assert "用户问题：\n你好" not in model.last_text
