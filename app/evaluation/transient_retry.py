"""
瞬时失败时在同一次 tools 节点内重跑工具（不抬 step_retry_count）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app.evaluation.error_class import classify_tool_outcome


def _tools_by_name(tools: list) -> dict[str, Any]:
    """把工具列表编成 name → tool。"""
    out: dict[str, Any] = {}
    for t in tools or []:
        name = getattr(t, "name", None)
        if name:
            out[str(name)] = t
    return out


def _args_for_call(ai: AIMessage | None, tool_call_id: str) -> dict[str, Any] | None:
    """从 AIMessage.tool_calls 取与 tool_call_id 对应的参数。"""
    if ai is None:
        return None
    for tc in ai.tool_calls or []:
        if str(tc.get("id") or "") == str(tool_call_id):
            args = tc.get("args") or {}
            return dict(args) if isinstance(args, dict) else {}
    return None


def _invoke_tool(tool: Any, args: dict[str, Any]) -> str:
    """调用单个 LangChain tool，统一成字符串结果。"""
    try:
        if hasattr(tool, "invoke"):
            raw = tool.invoke(args)
        elif callable(tool):
            raw = tool(**args)
        else:
            return "error: tool is not callable"
    except Exception as exc:  # noqa: BLE001 — 重试层捕获后交分类
        return f"error: {type(exc).__name__}: {exc}"
    return str(raw if raw is not None else "")


def last_ai_with_tool_calls(messages: list[BaseMessage] | None) -> AIMessage | None:
    """从消息列表末尾找带 tool_calls 的 AIMessage。"""
    for msg in reversed(messages or []):
        if isinstance(msg, AIMessage) and (msg.tool_calls or []):
            return msg
    return None


def retry_transient_tool_messages(
    *,
    prior_messages: list[BaseMessage] | None,
    tool_messages: list[ToolMessage],
    tools: list,
    max_retries: int = 2,
) -> tuple[list[ToolMessage], list[str]]:
    """
    对本轮 ToolMessage：若分类为 transient，按原参数最多再跑 ``max_retries`` 次。

    返回（可能替换内容后的 ToolMessage 列表, 日志行）。
    logic / ok 不重试。找不到工具或参数则保持原结果。
    """
    logs: list[str] = []
    if max_retries <= 0 or not tool_messages:
        return list(tool_messages), logs

    by_name = _tools_by_name(tools)
    ai = last_ai_with_tool_calls(prior_messages)
    out: list[ToolMessage] = []

    for msg in tool_messages:
        name = (msg.name or "").strip()
        content = str(msg.content or "")
        kind = classify_tool_outcome(content, name)
        if kind != "transient" or name == "terminate":
            out.append(msg)
            continue

        tool = by_name.get(name)
        args = _args_for_call(ai, str(msg.tool_call_id or ""))
        if tool is None or args is None:
            logs.append(
                f"transient_retry : skip name={name} "
                f"(missing tool or args) keep original"
            )
            out.append(msg)
            continue

        new_content = content
        attempts = 0
        while attempts < max_retries and classify_tool_outcome(new_content, name) == "transient":
            attempts += 1
            new_content = _invoke_tool(tool, args)
            logs.append(
                f"transient_retry : name={name} attempt={attempts}/{max_retries} "
                f"class={classify_tool_outcome(new_content, name)}"
            )

        # 仍瞬时：改写成契约失败，交给评价/reason（避免 timed_out=true 被当成 tool_ok）
        if classify_tool_outcome(new_content, name) == "transient":
            new_content = (
                f"error: transient retries exhausted after {attempts}: "
                f"{new_content[:400]}"
            )
            logs.append(f"transient_retry : name={name} exhausted → logic for eval")

        out.append(
            ToolMessage(
                content=new_content,
                tool_call_id=msg.tool_call_id,
                name=name,
            )
        )
    return out, logs
