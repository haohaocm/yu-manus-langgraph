"""TOK-1-SUM：summarize 出口截断 digest + 进模 trim。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.config import get_settings
from app.context.token_budget import estimate_messages_tokens, trim_messages_to_budget
from app.graph.nodes import _tool_results_digest, make_summarize_node


def test_tool_results_digest_truncates_long_tool_body() -> None:
    """单条超长 Tool 正文不得整段落进摘要。"""
    big = "Q" * 20000
    digest = _tool_results_digest(
        [ToolMessage(content=big, tool_call_id="t1", name="run_shell")],
        max_chars_per_tool=800,
    )
    assert big not in digest
    assert "[truncated]" in digest
    assert len(digest) < 2000


def test_summarize_prompt_trim_under_budget() -> None:
    """拼出的总结 prompt 在预算下可被 trim 压住。"""
    huge = "Z" * 30000
    prompt = [
        SystemMessage(content="sum-sys"),
        HumanMessage(
            content=(
                f"用户问题：\nx\n\n运行状态：completed\n结束原因：\n\n"
                f"工具结果摘要：\n- run_shell: {huge}\n\n"
                f"内部步骤日志：\n(none)\n\n请写出给用户的最终答复。"
            )
        ),
    ]
    before = estimate_messages_tokens(prompt, chars_per_token=4)
    assert before > 2500
    r = trim_messages_to_budget(prompt, 2500, chars_per_token=4)
    assert r.trimmed is True
    assert r.tokens_after <= 2500


def test_summarize_node_survives_huge_tool_history() -> None:
    """即使历史含超大 ToolMessage，digest 截断后 summarize 仍能完成（假模型）。"""

    class CaptureModel:
        """只记录最后一次 invoke/stream 的消息规模。"""

        def __init__(self) -> None:
            self.last_prompt_chars = 0

        def bind_tools(self, tools):  # noqa: ANN001
            return self

        def stream(self, prompt):  # noqa: ANN001
            text = ""
            for m in prompt:
                text += str(getattr(m, "content", "") or "")
            self.last_prompt_chars = len(text)
            yield AIMessage(content="总结完成-OK")

        def invoke(self, prompt):  # noqa: ANN001
            text = ""
            for m in prompt:
                text += str(getattr(m, "content", "") or "")
            self.last_prompt_chars = len(text)
            return AIMessage(content="总结完成-OK")

    get_settings.cache_clear()
    # 预算关闭时仍应靠 digest 截断活命
    model = CaptureModel()
    node = make_summarize_node(model)  # type: ignore[arg-type]
    state = {
        "status": "completed",
        "end_reason": "ok",
        "step_logs": ["step1 : ok"],
        "messages": [
            HumanMessage(content="请写文件"),
            ToolMessage(content="BLOB=" + ("Y" * 25000), tool_call_id="c1", name="run_shell"),
        ],
    }
    out = node(state)
    assert out["final_answer"] == "总结完成-OK"
    assert model.last_prompt_chars < 8000
    assert "summarize :" in (out["step_logs"][-1] if out["step_logs"] else "")
