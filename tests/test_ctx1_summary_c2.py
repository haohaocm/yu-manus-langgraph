"""摘要 hybrid：规则先挂 pending，攒批后再 LLM。"""

from langchain_core.messages import AIMessage, ToolMessage

from app.context.summary import (
    advance_rolling_summary,
    compact_facts_with_llm,
    rules_block_for_turns,
    update_rolling_summary,
    visible_summary_text,
)
from app.context.window import segment_turns
from tests.test_phase1_manus_graph import ScriptedChatModel


def _one_write_turn():
    return segment_turns(
        [
            AIMessage(
                content="writing file",
                tool_calls=[
                    {
                        "id": "1",
                        "name": "write_file",
                        "args": {
                            "path": "outputs/demo.txt",
                            "content": "hello",
                        },
                    }
                ],
            ),
            ToolMessage(content="ok", tool_call_id="1", name="write_file"),
        ]
    )


def test_compact_facts_with_llm_keeps_path_via_script():
    facts = rules_block_for_turns(_one_write_turn())
    llm = ScriptedChatModel(
        responses=[
            AIMessage(content="- wrote outputs/demo.txt via write_file (ok)")
        ]
    )
    out = compact_facts_with_llm(facts, llm)
    assert "outputs/demo.txt" in out
    assert llm.idx == 1


def test_hybrid_batches_before_llm():
    """batch=5 时单回合只进 pending，不调 LLM。"""
    turns = _one_write_turn()
    llm = ScriptedChatModel(
        responses=[AIMessage(content="- should-not-run")]
    )
    r = update_rolling_summary(
        "",
        turns,
        mode="hybrid",
        llm=llm,
        llm_batch_size=5,
    )
    assert r.pending_turn_count == 1
    assert "outputs/demo.txt" in r.pending_rules
    assert r.rolling_summary == ""
    assert llm.idx == 0
    vis = visible_summary_text(r.rolling_summary, r.pending_rules)
    assert "outputs/demo.txt" in vis


def test_hybrid_flushes_when_batch_reached():
    """pending 攒满 batch 后触发一次 LLM，并清空 pending。"""
    t0 = segment_turns(
        [
            AIMessage(
                content="t0",
                tool_calls=[{"id": "a", "name": "echo", "args": {}}],
            ),
            ToolMessage(content="r0", tool_call_id="a", name="echo"),
            AIMessage(
                content="t1",
                tool_calls=[{"id": "b", "name": "echo", "args": {}}],
            ),
            ToolMessage(content="r1", tool_call_id="b", name="echo"),
        ]
    )
    llm = ScriptedChatModel(
        responses=[AIMessage(content="- compact-batch")]
    )
    r = advance_rolling_summary(
        "",
        t0,
        summarized_through=-1,
        mode="hybrid",
        llm=llm,
        llm_batch_size=2,
    )
    assert r.summarized_through == 1
    assert r.pending_turn_count == 0
    assert "compact-batch" in r.rolling_summary
    assert llm.idx == 1


def test_hybrid_batch_size_one_immediate():
    """llm_batch_size=1 时挤出即压（便于单测即时路径）。"""
    turns = _one_write_turn()
    llm = ScriptedChatModel(
        responses=[AIMessage(content="- LLM: path=outputs/demo.txt kept")]
    )
    r = update_rolling_summary(
        "", turns, mode="hybrid", llm=llm, llm_batch_size=1
    )
    assert "LLM: path=outputs/demo.txt" in r.rolling_summary
    assert r.pending_turn_count == 0


def test_hybrid_without_llm_falls_back_to_rules():
    turns = _one_write_turn()
    r = update_rolling_summary("", turns, mode="hybrid", llm=None)
    assert "outputs/demo.txt" in r.rolling_summary
    assert r.pending_turn_count == 0
