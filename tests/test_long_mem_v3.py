"""LONG-MEM V3：结束节点抽偏好写 preferences.md；取消跳过。"""

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from app.config import Settings, get_settings
from app.context.long_mem import LongMemory, get_long_memory
from app.graph.nodes import make_persist_run_node
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_append_preferences_dedup(tmp_path: Path):
    mem = LongMemory()
    mem.append_preferences(["Prefer concise Chinese"], tmp_path)
    mem.append_preferences(["Prefer concise Chinese"], tmp_path)
    text = (tmp_path / "preferences.md").read_text(encoding="utf-8")
    assert text.count("Prefer concise Chinese") == 1


def test_maybe_update_preferences_writes(tmp_path: Path):
    mem = LongMemory()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content=json.dumps(
                    {"preferences": ["Prefer short Chinese replies"]},
                    ensure_ascii=False,
                )
            )
        ]
    )
    out = mem.maybe_update_preferences(
        user_text="以后请尽量用简短中文回复我",
        assistant_text="好的",
        model=model,
        status="completed",
        workspace=tmp_path,
        settings=Settings(
            workspace_root=str(tmp_path),
            long_mem_prefs_on_persist_enabled=True,
        ),
    )
    assert out.written
    assert "short Chinese" in (tmp_path / "preferences.md").read_text(
        encoding="utf-8"
    ) or "简短" in (tmp_path / "preferences.md").read_text(encoding="utf-8")


def test_maybe_update_preferences_skip_cancelled(tmp_path: Path):
    mem = LongMemory()
    model = ScriptedChatModel(
        responses=[
            AIMessage(content='{"preferences":["should-not-write"]}')
        ]
    )
    out = mem.maybe_update_preferences(
        user_text="请用中文",
        model=model,
        status="cancelled",
        workspace=tmp_path,
    )
    assert not out.written
    assert out.reason == "cancelled_skip"
    assert not (tmp_path / "preferences.md").exists()


def test_persist_run_node_updates_prefs(tmp_path: Path, monkeypatch):
    """persist_run 正常结束时写入 preferences.md。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("LONG_MEM_PREFS_ON_PERSIST_ENABLED", "true")
    get_settings.cache_clear()
    get_long_memory().invalidate()
    try:
        model = ScriptedChatModel(
            responses=[
                AIMessage(
                    content=json.dumps(
                        {"preferences": ["Use pnpm not npm"]},
                        ensure_ascii=False,
                    )
                )
            ]
        )
        node = make_persist_run_node(model, persist_event_log=False)
        state = {
            "messages": [HumanMessage(content="我习惯用 pnpm")],
            "status": "completed",
            "end_reason": "ok",
            "step": 1,
            "step_logs": ["step1 : done"],
            "final_answer": "已记下",
            "run_id": "run-pref-1",
            "suppressed_run_ids": [],
            "committed_run_ids": [],
        }
        out = node(state, {"configurable": {"thread_id": "t-pref"}})
        assert out.get("persist_run_done") is True
        assert out.get("long_mem_prefs_written") is True
        text = (tmp_path / "preferences.md").read_text(encoding="utf-8")
        assert "pnpm" in text.lower()
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()


def test_persist_run_cancelled_skips_prefs(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    get_long_memory().invalidate()
    try:
        model = ScriptedChatModel(
            responses=[
                AIMessage(content='{"preferences":["nope"]}')
            ]
        )
        node = make_persist_run_node(model, persist_event_log=False)
        out = node(
            {
                "messages": [HumanMessage(content="取消了")],
                "status": "cancelled",
                "end_reason": "user cancelled",
                "step": 1,
                "step_logs": [],
                "final_answer": "",
                "run_id": "run-pref-c",
                "suppressed_run_ids": [],
                "committed_run_ids": [],
            },
            {"configurable": {"thread_id": "t-c"}},
        )
        assert out.get("persist_run_done") is True
        assert not out.get("long_mem_prefs_written")
        assert not (tmp_path / "preferences.md").exists()
        # 模型未被消费：若误调会留下 idx；Scripted 无暴露，靠文件断言即可
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()
