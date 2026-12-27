"""投影可观测：把本轮发给模型的消息落盘，便于复盘。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.security.privacy_filter import PrivacyChannel, redact_payload
from app.tools.path_sandbox import get_workspace_root


def projection_dump_dir() -> Path:
    """投影 dump 目录：``{WORKSPACE_ROOT}/artifacts/projection_dumps``。"""
    path = (get_workspace_root() / "artifacts" / "projection_dumps").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _role_of(msg: BaseMessage) -> str:
    """推断消息角色名，便于 JSON 阅读。"""
    if isinstance(msg, SystemMessage):
        return "system"
    if isinstance(msg, HumanMessage):
        return "human"
    if isinstance(msg, AIMessage):
        return "ai"
    if isinstance(msg, ToolMessage):
        return "tool"
    return type(msg).__name__


def serialize_message(msg: BaseMessage) -> dict[str, Any]:
    """把单条消息收成可 JSON 序列化的小字典。"""
    row: dict[str, Any] = {
        "role": _role_of(msg),
        "type": type(msg).__name__,
        "content": getattr(msg, "content", None),
    }
    if isinstance(msg, AIMessage) and msg.tool_calls:
        row["tool_calls"] = msg.tool_calls
    if isinstance(msg, ToolMessage):
        row["name"] = getattr(msg, "name", None)
        row["tool_call_id"] = getattr(msg, "tool_call_id", None)
    return row


def dump_projected_messages(
    messages: list[BaseMessage],
    *,
    step: int | None = None,
    extra: dict[str, Any] | None = None,
    directory: Path | None = None,
) -> Path:
    """
    将本轮投影（含 System / NEXT_STEP 的完整 invoke 列表）写入 json。

    返回写入路径。目录默认在工作区 ``artifacts/projection_dumps``。
    """
    out_dir = directory or projection_dump_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    step_part = f"step{step}_" if step is not None else ""
    path = out_dir / f"{stamp}_{step_part}projection.json"
    payload: dict[str, Any] = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "step": step,
        "message_count": len(messages),
        "messages": [
            redact_payload(serialize_message(m), channel=PrivacyChannel.LOG)
            for m in messages
        ],
    }
    if extra:
        payload["extra"] = redact_payload(extra, channel=PrivacyChannel.LOG)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path
