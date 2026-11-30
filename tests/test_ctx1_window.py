"""CTX-1 阶段 A：回合切割与近窗/过期双桶。"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.project import project_messages
from app.context.window import (
    flatten_turns,
    peel_first_user,
    segment_turns,
    split_recent_older,
)


def _eight_tool_turns() -> list:
    """构造：首问 + 8 个「AI+Tool」回合。"""
    msgs = [HumanMessage(content="Q")]
    for i in range(8):
        msgs.append(
            AIMessage(
                content=f"think-{i}",
                tool_calls=[
                    {
                        "id": f"id{i}",
                        "name": "echo",
                        "args": {"i": i},
                    }
                ],
            )
        )
        msgs.append(
            ToolMessage(content=f"result-{i}", tool_call_id=f"id{i}", name="echo")
        )
    return msgs


def test_segment_turns_keeps_ai_and_tool_together():
    """segment_turns：得到全部 8 个 Turn，且 AI 与 Tool 同桶。"""
    first, rest = peel_first_user(_eight_tool_turns())
    assert first is not None and first.content == "Q"
    turns = segment_turns(rest)
    assert len(turns) == 8
    for i, turn in enumerate(turns):
        assert turn.index == i
        assert len(turn.messages) == 2
        assert isinstance(turn.messages[0], AIMessage)
        assert turn.messages[0].content == f"think-{i}"
        assert isinstance(turn.messages[1], ToolMessage)
        assert turn.messages[1].content == f"result-{i}"


def test_split_recent_older_k5():
    """split_recent_older(k=5)：recent=后 5 回合，older=前 3 回合。"""
    _, rest = peel_first_user(_eight_tool_turns())
    turns = segment_turns(rest)
    recent, older = split_recent_older(turns, 5)
    assert len(recent) == 5
    assert len(older) == 3
    assert [t.ai.content for t in older] == ["think-0", "think-1", "think-2"]
    assert [t.ai.content for t in recent] == [
        "think-3",
        "think-4",
        "think-5",
        "think-6",
        "think-7",
    ]
    # Tool 未与 AI 拆散
    assert all(len(t.messages) == 2 for t in recent + older)


def test_split_when_fewer_than_k():
    """回合数 ≤ k 时 older 为空。"""
    turns = segment_turns([AIMessage(content="a"), AIMessage(content="b")])
    recent, older = split_recent_older(turns, 5)
    assert len(recent) == 2 and older == []


def test_project_messages_uses_window_helpers():
    """近窗投影行为与双桶一致：首问 + 最近 5 回合原文。"""
    msgs = _eight_tool_turns()
    out = project_messages(msgs, max_turns=5)
    assert out[0].content == "Q"
    flat = flatten_turns(split_recent_older(segment_turns(peel_first_user(msgs)[1]), 5)[0])
    assert [m.content for m in out[1:]] == [m.content for m in flat]
    assert len([m for m in out if isinstance(m, AIMessage)]) == 5
