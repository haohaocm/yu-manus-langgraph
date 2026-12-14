"""LONG-MEM V1：cache、开跑 refresh、reason 注入截断块。"""

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from app.config import Settings, get_settings
from app.context.long_mem import (
    LongMemory,
    format_long_mem_reason_block,
    get_long_memory,
    render_agent_md,
)
from app.context.long_mem.store import _truncate
from app.graph.nodes import make_reason_node
from app.prompts import is_reason_control_human
from app.runtime.ingress import prepare_ingress
from app.tools.local_tools import terminate
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_truncate_adds_ellipsis():
    assert _truncate("abcdef", 4) == "abc…"
    assert _truncate("ab", 10) == "ab"


def test_long_memory_cache_refresh(tmp_path: Path):
    """refresh 后 get 命中；改盘后须再 refresh 才更新。"""
    mem = LongMemory()
    (tmp_path / "agent.md").write_text(
        render_agent_md(human="- rule-one"),
        encoding="utf-8",
    )
    snap1 = mem.refresh(tmp_path)
    assert "rule-one" in snap1.rules_text
    assert mem.get(tmp_path) is snap1

    (tmp_path / "agent.md").write_text(
        render_agent_md(human="- rule-two"),
        encoding="utf-8",
    )
    assert "rule-one" in (mem.get(tmp_path).rules_text if mem.get(tmp_path) else "")
    snap2 = mem.refresh(tmp_path)
    assert "rule-two" in snap2.rules_text


def test_format_reason_block_truncates(tmp_path: Path):
    """超长规则被截断且带 [long_mem] 头。"""
    mem = LongMemory()
    big = "X" * 500
    (tmp_path / "agent.md").write_text(
        render_agent_md(human=big),
        encoding="utf-8",
    )
    mem.refresh(tmp_path)
    block = mem.format_reason_block(tmp_path, max_chars=120)
    assert block.startswith("[long_mem]")
    assert "[long_mem.rules]" in block
    assert len(block) <= 120


def test_prepare_ingress_refreshes_long_mem(tmp_path: Path, monkeypatch):
    """开跑 prepare_ingress 会按 WORKSPACE_ROOT 刷新全局 cache。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    try:
        (tmp_path / "agent.md").write_text(
            render_agent_md(auto="- from-ingress"),
            encoding="utf-8",
        )
        (tmp_path / "preferences.md").write_text(
            "- Prefer short answers\n",
            encoding="utf-8",
        )
        get_long_memory().invalidate()
        prepare_ingress("hi", thread_id=None, max_steps=2, resume=False)
        snap = get_long_memory().get(tmp_path)
        assert snap is not None
        assert "from-ingress" in snap.rules_text
        assert "short answers" in snap.preferences_raw
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()


def test_reason_injects_long_mem_block(tmp_path: Path, monkeypatch):
    """reason 的 Human next_prompt 含 [long_mem] 与规则正文。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("LONG_MEM_PROMPT_MAX_CHARS", "4000")
    get_settings.cache_clear()
    try:
        (tmp_path / "agent.md").write_text(
            render_agent_md(human="- Must use pytest"),
            encoding="utf-8",
        )
        get_long_memory().refresh(tmp_path)

        class _Cap(ScriptedChatModel):
            last_messages: list = []

            def _generate(self, messages, stop=None, **kwargs):
                type(self).last_messages = list(messages)
                return super()._generate(messages, stop=stop, **kwargs)

        _Cap.last_messages = []
        model = _Cap(responses=[AIMessage(content="ok")])
        reason = make_reason_node(model, [terminate])
        out = reason(
            {
                "messages": [HumanMessage(content="你好")],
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
            }
        )
        assert out.get("status") in {"completed", "finished", "running"}
        humans = [
            str(m.content)
            for m in _Cap.last_messages
            if isinstance(m, HumanMessage)
        ]
        assert any("[long_mem]" in h and "Must use pytest" in h for h in humans)
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()


def test_is_reason_control_human_skips_long_mem():
    assert is_reason_control_human("[long_mem] cross-session\n[long_mem.rules]\nx")
    assert not is_reason_control_human("请记住用 pytest")


def test_format_helper_uses_settings_cap(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("LONG_MEM_PROMPT_MAX_CHARS", "80")
    get_settings.cache_clear()
    try:
        (tmp_path / "agent.md").write_text(
            render_agent_md(human="Y" * 200),
            encoding="utf-8",
        )
        get_long_memory().refresh(tmp_path)
        block = format_long_mem_reason_block(settings=get_settings())
        assert block.startswith("[long_mem]")
        assert len(block) <= 80
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()
