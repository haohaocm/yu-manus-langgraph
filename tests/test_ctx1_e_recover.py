"""回查闭环：关键事实只在落盘文件；投影给出 path；假模型 read_file 后答对。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.context.project import build_model_context
from app.manus import run_manus
from app.tools.fs_tools import read_file
from app.tools.local_tools import terminate
from tests.test_phase1_manus_graph import ScriptedChatModel

SECRET = "CTX1-E-SECRET-TOKEN-42"
REL_PATH = "artifacts/tool_outputs/old_echo.txt"


def _persisted_preview(path: str) -> str:
    return (
        "[tool_result_persisted]\n"
        "tool=echo\n"
        "chars=9999\n"
        f"path={path}\n"
        "preview:\n"
        "(truncated preview without secret)\n"
        "hint: use read_file on path for full content"
    )


def _history_with_old_persisted_turn() -> list:
    """首问 + turn0 落盘线索 + 7 个填充回合，使 turn0 进入 older。"""
    msgs: list = [HumanMessage(content="早期工具结果里的密钥是什么？请读回文件再回答。")]
    msgs.append(
        AIMessage(
            content="call-echo-long",
            tool_calls=[{"id": "c0", "name": "echo", "args": {}}],
        )
    )
    msgs.append(
        ToolMessage(
            content=_persisted_preview(REL_PATH),
            tool_call_id="c0",
            name="echo",
        )
    )
    for i in range(1, 8):
        msgs.append(
            AIMessage(
                content=f"filler-{i}",
                tool_calls=[{"id": f"c{i}", "name": "echo", "args": {"i": i}}],
            )
        )
        msgs.append(
            ToolMessage(
                content=f"filler-result-{i}",
                tool_call_id=f"c{i}",
                name="echo",
            )
        )
    return msgs


def test_projection_hides_secret_but_keeps_pointer(tmp_path: Path, monkeypatch):
    """近窗无密钥；投影旁注/pending 含 path。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("CONTEXT_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("CONTEXT_SUMMARY_MODE", "rules")
    monkeypatch.setenv("CONTEXT_MAX_TURNS", "5")
    get_settings.cache_clear()

    full = tmp_path / REL_PATH
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(f"noise\nsecret={SECRET}\nend\n", encoding="utf-8")

    built = build_model_context(
        _history_with_old_persisted_turn(),
        max_turns=5,
        summary_enabled=True,
        summary_mode="rules",
    )
    near = "\n".join(
        str(getattr(m, "content", ""))
        for m in built.messages
        if not (
            isinstance(m, HumanMessage)
            and "[context_projection]" in str(m.content)
        )
    )
    assert SECRET not in near
    side = next(
        str(m.content)
        for m in built.messages
        if isinstance(m, HumanMessage) and "[context_projection]" in str(m.content)
    )
    assert REL_PATH in side
    assert any(p.path == REL_PATH for p in built.pointers)


def test_e2e_fake_model_read_file_recovers_secret(tmp_path: Path, monkeypatch):
    """假模型：按 pointer 路径 read_file → terminate → summarize 含密钥。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("CONTEXT_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("CONTEXT_SUMMARY_MODE", "rules")
    monkeypatch.setenv("CONTEXT_MAX_TURNS", "5")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CHECKPOINT_ENABLED", "false")
    get_settings.cache_clear()

    full = tmp_path / REL_PATH
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(f"noise\nsecret={SECRET}\nend\n", encoding="utf-8")

    # 把「已有长历史」注入：先跑一轮空，再用带历史的图较复杂；
    # 这里直接测「当前用户追问 + 工具链」且模型必须 read 该 path。
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="need file",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": REL_PATH},
                        "id": "rf1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="got it",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {
                            "reason": "recovered secret from file",
                            "outcome": "success",
                        },
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=f"密钥是 {SECRET}。"),
        ]
    )

    out = run_manus(
        f"请用 read_file 读取 {REL_PATH}，告诉我里面的 secret= 值，然后结束。",
        model=model,
        max_steps=6,
        tools=[read_file, terminate],
    )
    assert out["status"] == "completed"
    assert SECRET in out["answer"]
    logs = "\n".join(out["step_logs"])
    assert "read_file" in logs
    assert "terminate" in logs


def test_e2e_with_prior_projection_then_recover(tmp_path: Path, monkeypatch):
    """
    更贴近 E：历史里已有落盘 turn；新一轮 reason 投影含 path；
    假模型先 read_file 再作答。
    """
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("CONTEXT_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("CONTEXT_SUMMARY_MODE", "rules")
    monkeypatch.setenv("CONTEXT_MAX_TURNS", "5")
    get_settings.cache_clear()

    full = tmp_path / REL_PATH
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(f"secret={SECRET}\n", encoding="utf-8")

    history = _history_with_old_persisted_turn()
    built = build_model_context(
        history, max_turns=5, summary_enabled=True, summary_mode="rules"
    )
    assert REL_PATH in "\n".join(str(m.content) for m in built.messages)
    assert SECRET not in "\n".join(
        str(m.content)
        for m in built.messages
        if isinstance(m, ToolMessage)
    )

    from app.graph.build import build_manus_graph

    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="recover",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": REL_PATH},
                        "id": "rf2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"reason": "ok", "outcome": "success"},
                        "id": "t2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=f"从文件读回：{SECRET}"),
        ]
    )
    tools = [read_file, terminate]
    graph = build_manus_graph(model, tools)
    # 续在已有历史上再跑：追加一轮用户追问
    state = {
        "messages": history
        + [HumanMessage(content="根据早期落盘文件，secret 是什么？")],
        "step": 0,
        "max_steps": 8,
        "status": "running",
        "step_logs": [],
        "final_answer": "",
        "end_reason": "",
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "rolling_summary": built.rolling_summary,
        "summary_through_turn": built.summary_through_turn,
        "summary_pending_rules": built.summary_pending_rules,
        "summary_pending_turn_count": built.summary_pending_turn_count,
    }
    result = graph.invoke(state)
    assert result.get("status") in {"completed", "finished"}
    answer = result.get("final_answer") or ""
    assert SECRET in answer
