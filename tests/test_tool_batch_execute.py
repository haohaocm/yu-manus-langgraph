"""S3：make_tools_node 路径感知切批执行（write + list 同批不再竞态）。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.config import get_settings
from app.graph.nodes import make_tools_node
from app.prompts import NEXT_STEP_PROMPT
from app.tools.fs_tools import list_dir
from app.tools.fs_write import write_file


def _env(monkeypatch, tmp_path: Path, *, path_aware: bool = True) -> None:
    """测试用工作区 + 关 HITL + 切批开关。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("TOOL_BATCH_PATH_AWARE", "true" if path_aware else "false")
    monkeypatch.setenv("CRED_SCORE_ENABLED", "false")
    monkeypatch.setenv("TOOL_FAILURE_FEEDBACK_ENABLED", "false")
    get_settings.cache_clear()


def test_tools_node_write_then_list_same_step(tmp_path: Path, monkeypatch):
    """同一步两写 + list 父目录：切批后 list 成功且文件存在。"""
    _env(monkeypatch, tmp_path, path_aware=True)
    node = make_tools_node([write_file, list_dir])
    ai = AIMessage(
        content="write",
        tool_calls=[
            {
                "name": "write_file",
                "args": {"path": "ui/a.txt", "content": "A"},
                "id": "w1",
                "type": "tool_call",
            },
            {
                "name": "write_file",
                "args": {"path": "ui/b.txt", "content": "B"},
                "id": "w2",
                "type": "tool_call",
            },
            {
                "name": "list_dir",
                "args": {"path": "ui"},
                "id": "l1",
                "type": "tool_call",
            },
        ],
    )
    out = node(
        {
            "messages": [ai],
            "step": 1,
            "step_logs": [],
            "status": "running",
            "plan": [],
            "plan_step_index": 0,
        }
    )
    msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(msgs) == 3
    by_id = {m.tool_call_id: m for m in msgs}
    assert str(by_id["w1"].content).startswith("ok")
    assert str(by_id["w2"].content).startswith("ok")
    list_body = str(by_id["l1"].content)
    assert not list_body.startswith("error:")
    assert "a.txt" in list_body and "b.txt" in list_body
    assert (tmp_path / "ui" / "a.txt").read_text(encoding="utf-8") == "A"
    assert any("tool_batches=" in x for x in out.get("step_logs") or [])


def test_next_step_prompt_has_batching_guidance():
    """S4：提示词含并行/写后读引导。"""
    text = NEXT_STEP_PROMPT.lower()
    assert "parallel" in text
    assert "list_dir" in text or "write" in text
