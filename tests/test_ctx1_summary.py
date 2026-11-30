"""滚动摘要（规则版）单测。"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.context.summary import (
    advance_rolling_summary,
    format_summary_block,
    select_ejected_turns,
    summarize_turn_rules,
    update_rolling_summary,
    visible_summary_text,
)
from app.context.window import peel_first_user, segment_turns, split_recent_older


def _eight_turns():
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


def test_summarize_turn_rules_contains_facts_only():
    turn = segment_turns(
        [
            AIMessage(
                content="writing",
                tool_calls=[
                    {
                        "id": "1",
                        "name": "write_file",
                        "args": {"path": "outputs/a.txt", "content": "x"},
                    }
                ],
            ),
            ToolMessage(content="ok", tool_call_id="1", name="write_file"),
        ]
    )[0]
    text = summarize_turn_rules(turn)
    assert "turn=0" in text
    assert "write_file" in text
    assert "outputs/a.txt" in text
    assert "ok" in text


def test_incremental_summary_when_window_slides():
    """先摘要 older=0..2；再挤出 turn3 时只增量追加。"""
    _, rest = peel_first_user(_eight_turns())
    turns = segment_turns(rest)
    recent, older = split_recent_older(turns, 5)
    assert len(older) == 3 and len(recent) == 5

    r1 = advance_rolling_summary("", older, summarized_through=-1, mode="rules")
    assert r1.summarized_through == 2
    assert "think-0" in r1.rolling_summary and "think-2" in r1.rolling_summary
    assert r1.rolling_summary.count("turn=0") == 1
    assert r1.pending_turn_count == 0

    msgs = _eight_turns()
    msgs.append(
        AIMessage(
            content="think-8",
            tool_calls=[{"id": "id8", "name": "echo", "args": {}}],
        )
    )
    msgs.append(ToolMessage(content="result-8", tool_call_id="id8", name="echo"))
    _, rest2 = peel_first_user(msgs)
    turns2 = segment_turns(rest2)
    _, older2 = split_recent_older(turns2, 5)
    ejected = select_ejected_turns(older2, summarized_through=r1.summarized_through)
    assert [t.index for t in ejected] == [3]

    r2 = advance_rolling_summary(
        r1.rolling_summary,
        older2,
        summarized_through=r1.summarized_through,
        mode="rules",
    )
    assert r2.summarized_through == 3
    assert r2.rolling_summary.count("turn=0") == 1
    assert "think-3" in r2.rolling_summary


def test_update_empty_ejected_noop():
    prev = "## Rolling summary\n- turn=0 tools=[echo]"
    r = update_rolling_summary(prev, [], mode="rules")
    assert r.rolling_summary == prev


def test_format_and_visible_summary():
    assert format_summary_block("") == ""
    assert format_summary_block("hello").startswith("## Rolling summary")
    vis = visible_summary_text("## Rolling summary\n- a", "- b")
    assert "Pending facts" in vis and "- b" in vis
