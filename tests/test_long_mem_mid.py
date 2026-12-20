"""
LONG-MEM-MID M0：证实「续聊第二条记住」是否已由 V2 开跑快路径覆盖。

产品口径：同一会话后发的用户消息 = 新一轮 run（可带同一 thread_id），
每轮都会再调 maybe_remember_rules；不等于同一次 SSE 里插嘴。
"""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage

from app.config import Settings, get_settings
from app.context.long_mem import (
    get_long_memory,
    match_remember_rules_intent,
    parse_agent_md_sections,
)
from app.context.long_mem.store import LongMemory
from app.manus import run_manus
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


def _terminate_msg(reason: str = "ok") -> AIMessage:
    """假模型：直接 terminate。"""
    return AIMessage(
        content="done",
        tool_calls=[
            {
                "name": "terminate",
                "args": {"outcome": "success", "reason": reason},
                "id": "t_mid",
                "type": "tool_call",
            }
        ],
    )


def test_m0_mid_means_next_user_message_not_in_stream_inject():
    """口径烟测：中途 = 后续用户消息触发词，不是无关键词的普通话。"""
    assert match_remember_rules_intent("请记住：提交说明用中文").matched
    assert not match_remember_rules_intent("继续改 login.py").matched


def test_m0_continue_thread_second_turn_remember_writes(
    tmp_path: Path, monkeypatch
):
    """
    同 thread 先普通任务，再发「请记住」→ agent.md Auto 有条。

    若本测绿：主路径已覆盖用户说的「聊到一半再记住」（续聊新消息）。
    """
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CHECKPOINT_ENABLED", "false")
    monkeypatch.setenv("LONG_MEM_RULES_FASTPATH_ENABLED", "true")
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    monkeypatch.setenv("LONG_MEM_PREFS_ON_PERSIST_ENABLED", "false")
    get_settings.cache_clear()
    get_long_memory().invalidate()
    tid = "mid-m0-thread-1"
    try:
        # 第一轮：无「记住」——进主图后立刻结束
        model1 = ScriptedChatModel(
            responses=[
                _terminate_msg("round1"),
                AIMessage(content="第一轮完成。"),
            ]
        )
        out1 = run_manus(
            "请直接结束本轮，不要改文件",
            model=model1,
            max_steps=5,
            tools=get_phase1_tools(),
            thread_id=tid,
            use_checkpoint=False,
            persist_event_log=False,
        )
        assert out1["status"] == "completed"
        assert out1["thread_id"] == tid
        assert not (tmp_path / "agent.md").exists()

        # 第二轮：仅记规则——应走快路径写入（证实续聊仍会调 V2）
        model2 = ScriptedChatModel(
            responses=[
                AIMessage(
                    content=json.dumps(
                        {
                            "rules": ["Commit messages must be in Chinese"],
                            "only_remember": True,
                        },
                        ensure_ascii=False,
                    )
                )
            ]
        )
        out2 = run_manus(
            "请记住：提交说明必须用中文",
            model=model2,
            max_steps=5,
            tools=[],
            thread_id=tid,
            use_checkpoint=False,
            persist_event_log=False,
        )
        assert out2["status"] == "completed"
        assert out2.get("long_mem_rules_written") is True
        assert out2.get("steps", 0) == 0
        auto = parse_agent_md_sections(
            (tmp_path / "agent.md").read_text(encoding="utf-8")
        ).auto
        assert "Chinese" in auto or "中文" in auto
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()


def test_m0_remember_plus_other_task_writes_without_early_exit_flag(
    tmp_path: Path,
):
    """
    「记住 + 还有别的活」：应写入，且 early_exit=False（继续主图由调用方决定）。

    不跑完整 run_manus 图，避免脚本过脆；只钉 maybe_remember_rules 语义。
    """
    mem = LongMemory()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content=json.dumps(
                    {
                        "rules": ["Use pytest for all tests"],
                        "only_remember": False,
                    },
                    ensure_ascii=False,
                )
            )
        ]
    )
    out = mem.maybe_remember_rules(
        "请记住用 pytest，然后改 login.py",
        model,
        workspace=tmp_path,
        settings=Settings(
            workspace_root=str(tmp_path),
            long_mem_rules_fastpath_enabled=True,
        ),
    )
    assert out.triggered and out.written
    assert out.early_exit is False
    auto = parse_agent_md_sections(
        (tmp_path / "agent.md").read_text(encoding="utf-8")
    ).auto
    assert "pytest" in auto.lower()


def test_m1_append_auto_rules_dedupes_same_body(tmp_path: Path):
    """M1：同一条文连写两次，Auto 仍只有一条。"""
    mem = LongMemory()
    _s1, a1 = mem.append_auto_rules(["提交说明用中文"], tmp_path)
    _s2, a2 = mem.append_auto_rules(["提交说明用中文"], tmp_path)
    assert a1 == ("提交说明用中文",)
    assert a2 == ()
    auto = parse_agent_md_sections(
        (tmp_path / "agent.md").read_text(encoding="utf-8")
    ).auto
    assert auto.count("提交说明用中文") == 1


def test_m1_append_auto_rules_keeps_different_bodies(tmp_path: Path):
    """M1：不同条文仍可各写一条。"""
    mem = LongMemory()
    mem.append_auto_rules(["规则甲"], tmp_path)
    _s, added = mem.append_auto_rules(["规则乙"], tmp_path)
    assert added == ("规则乙",)
    auto = parse_agent_md_sections(
        (tmp_path / "agent.md").read_text(encoding="utf-8")
    ).auto
    assert "规则甲" in auto and "规则乙" in auto


def test_m1_maybe_remember_all_duplicates_reason(tmp_path: Path):
    """M1：重复记住 → written=False，reason=all_duplicates。"""
    mem = LongMemory()
    mem.append_auto_rules(["Always run pytest"], tmp_path)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content=json.dumps(
                    {
                        "rules": ["Always run pytest"],
                        "only_remember": True,
                    }
                )
            )
        ]
    )
    out = mem.maybe_remember_rules(
        "请记住：提交前必须先跑 pytest",
        model,
        workspace=tmp_path,
        settings=Settings(
            workspace_root=str(tmp_path),
            long_mem_rules_fastpath_enabled=True,
        ),
    )
    assert out.triggered
    assert out.written is False
    assert out.reason == "all_duplicates"
    assert out.early_exit is True
