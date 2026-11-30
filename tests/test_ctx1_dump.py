"""投影 dump 可观测性。"""

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.context.dump import dump_projected_messages, serialize_message


def test_dump_projected_messages_writes_json(tmp_path: Path):
    msgs = [
        SystemMessage(content="sys"),
        HumanMessage(content="[context_projection]\n## Rolling summary\n- t"),
        HumanMessage(content="Q"),
        AIMessage(content="hi"),
    ]
    path = dump_projected_messages(
        msgs,
        step=3,
        extra={"pointer_count": 2},
        directory=tmp_path,
    )
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["step"] == 3
    assert data["message_count"] == 4
    assert data["messages"][0]["role"] == "system"
    assert data["messages"][1]["role"] == "human"
    assert "context_projection" in data["messages"][1]["content"]
    assert data["extra"]["pointer_count"] == 2


def test_serialize_ai_with_tools():
    msg = AIMessage(
        content="x",
        tool_calls=[{"id": "1", "name": "read_file", "args": {"path": "a.txt"}}],
    )
    row = serialize_message(msg)
    assert row["role"] == "ai"
    assert row["tool_calls"][0]["name"] == "read_file"
