"""LONG-MEM V2：触发匹配、假模型抽取、写 agent.md、早退。"""

import json
from pathlib import Path

from langchain_core.messages import AIMessage

from app.config import Settings, get_settings
from app.context.long_mem import (
    LongMemory,
    get_long_memory,
    match_remember_rules_intent,
    parse_agent_md_sections,
)
from app.manus import run_manus
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_match_remember_rules_intent():
    hit = match_remember_rules_intent("请记住：测试必须用真实数据库")
    assert hit.matched
    assert hit.only_remember_heuristic

    miss = match_remember_rules_intent("帮我改一下 login.py")
    assert not miss.matched

    both = match_remember_rules_intent("请记住用 pytest，然后改 login.py")
    assert both.matched
    assert not both.only_remember_heuristic


def test_append_auto_rules_preserves_human(tmp_path: Path):
    mem = LongMemory()
    (tmp_path / "agent.md").write_text(
        "# Agent rules\n\n## Human\n\n- keep me\n\n## Auto\n\n",
        encoding="utf-8",
    )
    _snap, added = mem.append_auto_rules(["必须用真实 DB"], tmp_path)
    assert added == ("必须用真实 DB",)
    text = (tmp_path / "agent.md").read_text(encoding="utf-8")
    sec = parse_agent_md_sections(text)
    assert "keep me" in sec.human
    assert "必须用真实 DB" in sec.auto


def test_maybe_remember_rules_writes_and_early_exit(tmp_path: Path):
    mem = LongMemory()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content=json.dumps(
                    {
                        "rules": ["Integration tests must hit real DB"],
                        "only_remember": True,
                    },
                    ensure_ascii=False,
                )
            )
        ]
    )
    out = mem.maybe_remember_rules(
        "请记住：集成测试必须打真实数据库",
        model,
        workspace=tmp_path,
        settings=Settings(
            workspace_root=str(tmp_path),
            long_mem_rules_fastpath_enabled=True,
        ),
    )
    assert out.triggered and out.written and out.early_exit
    auto = parse_agent_md_sections(
        (tmp_path / "agent.md").read_text(encoding="utf-8")
    ).auto
    assert "Integration tests must hit real DB" in auto or "真实" in auto


def test_maybe_remember_rules_no_trigger_no_file(tmp_path: Path):
    mem = LongMemory()
    model = ScriptedChatModel(
        responses=[AIMessage(content='{"rules":["x"],"only_remember":true}')]
    )
    out = mem.maybe_remember_rules(
        "列出当前目录",
        model,
        workspace=tmp_path,
    )
    assert not out.triggered
    assert not (tmp_path / "agent.md").exists()


def test_run_manus_early_exit_remember_rules(tmp_path: Path, monkeypatch):
    """假模型：仅记规则 → completed、steps=0、文件含规则。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CHECKPOINT_ENABLED", "false")
    monkeypatch.setenv("LONG_MEM_RULES_FASTPATH_ENABLED", "true")
    get_settings.cache_clear()
    get_long_memory().invalidate()
    try:
        model = ScriptedChatModel(
            responses=[
                AIMessage(
                    content=json.dumps(
                        {
                            "rules": ["Always run pytest before commit"],
                            "only_remember": True,
                        }
                    )
                )
            ]
        )
        out = run_manus(
            "请记住：提交前必须先跑 pytest",
            model=model,
            max_steps=5,
            tools=[],
            use_checkpoint=False,
            persist_event_log=False,
        )
        assert out["status"] == "completed"
        assert out.get("steps", out.get("step", -1)) == 0 or out["steps"] == 0
        assert out.get("long_mem_rules_written") is True
        assert "agent.md" in (out.get("answer") or "") or "pytest" in (
            out.get("answer") or ""
        ).lower()
        text = (tmp_path / "agent.md").read_text(encoding="utf-8")
        assert "pytest" in text.lower()
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()
