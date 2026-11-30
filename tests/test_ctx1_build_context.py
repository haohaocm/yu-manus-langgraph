"""完备投影组装器与 reason 接入。"""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.config import get_settings
from app.context.project import build_model_context, project_messages
from app.graph.nodes import make_reason_node
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


def _n_echo_turns(n: int) -> list:
    msgs = [HumanMessage(content="user-q")]
    for i in range(n):
        msgs.append(
            AIMessage(
                content=f"think-{i}",
                tool_calls=[
                    {"id": f"id{i}", "name": "echo", "args": {"i": i}},
                ],
            )
        )
        msgs.append(
            ToolMessage(content=f"result-{i}", tool_call_id=f"id{i}", name="echo")
        )
    return msgs


def test_build_model_context_includes_summary_and_near_window():
    msgs = _n_echo_turns(8)
    built = build_model_context(
        msgs,
        max_turns=5,
        summary_enabled=True,
        summary_mode="rules",
        pointer_max=20,
        llm_batch_size=5,
    )
    # 旁注 + 首问 + 近窗 5 个 AI（及 tool）
    assert any(
        isinstance(m, HumanMessage) and "[context_projection]" in str(m.content)
        for m in built.messages
    )
    assert any(
        isinstance(m, HumanMessage) and m.content == "user-q" for m in built.messages
    )
    ai_contents = [m.content for m in built.messages if isinstance(m, AIMessage)]
    assert ai_contents == [
        "think-3",
        "think-4",
        "think-5",
        "think-6",
        "think-7",
    ]
    assert "think-0" in built.rolling_summary or "think-0" in built.summary_pending_rules
    assert built.summary_through_turn == 2
    assert built.pointers  # older 至少有 turn 级线索


def test_project_messages_still_near_window_only():
    msgs = _n_echo_turns(8)
    out = project_messages(msgs, max_turns=5)
    assert not any("[context_projection]" in str(getattr(m, "content", "")) for m in out)
    assert [m.content for m in out if isinstance(m, AIMessage)][-1] == "think-7"


def test_reason_writes_summary_state(monkeypatch):
    """reason 返回中应带上滚动摘要字段。"""
    monkeypatch.setenv("CONTEXT_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("CONTEXT_SUMMARY_MODE", "rules")
    get_settings.cache_clear()

    model = ScriptedChatModel(
        responses=[AIMessage(content="done-no-tools")]
    )
    reason = make_reason_node(model, get_phase1_tools())
    state = {
        "messages": _n_echo_turns(8),
        "step": 0,
        "max_steps": 10,
        "step_logs": [],
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "rolling_summary": "",
        "summary_through_turn": -1,
        "summary_pending_rules": "",
        "summary_pending_turn_count": 0,
    }
    out = reason(state)
    assert out["status"] in {"completed", "finished", "running"}
    assert "rolling_summary" in out
    assert int(out["summary_through_turn"]) >= 0
    # 脚本模型收到的请求应含投影旁注
    # ScriptedChatModel 不记录 messages；用 build 再断言逻辑即可
    assert out.get("summary_through_turn") == 2

    get_settings.cache_clear()
