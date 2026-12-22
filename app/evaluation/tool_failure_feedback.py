"""工具契约失败摘要：从 ToolMessage 提取整理，供回喂 reason（ERR-1）。"""

from __future__ import annotations

from typing import Any, Sequence

from langchain_core.messages import BaseMessage, ToolMessage

from app.evaluation.error_class import ErrorClass, classify_tool_outcome


def truncate_failure_text(text: str, *, head: int = 240, tail: int = 120) -> str:
    """
    截断失败正文：保留开头与结尾，中间过长则省略。

    空串返回空；未超长则原样返回。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    limit = int(head) + int(tail) + 32
    if len(raw) <= limit:
        return raw
    h = max(0, int(head))
    t = max(0, int(tail))
    return f"{raw[:h]}\n…(truncated)…\n{raw[-t:]}"


def hint_for_tool_failure(tool: str, summary: str, error_class: ErrorClass) -> str:
    """
    按规则生成一句可行动 hint（不调 LLM）。

    覆盖路径/沙箱、exit_code、检索空/错、默认修正参数。
    """
    _ = error_class
    name = (tool or "").strip()
    low = (summary or "").lower()

    if "path" in low or "sandbox" in low or "workspace" in low or "nul" in low:
        return "Check path is under WORKSPACE_ROOT; try list_dir or fix relative path."
    if "exit_code" in low and name in ("run_shell", "shell", ""):
        return "Inspect stderr/exit_code; fix the command—do not blindly rerun the same call."
    if name == "semantic_search":
        if "hits=0" in low or "no hits" in low:
            return "Try different keywords or rebuild=true; do not treat empty hits as facts."
        if "error:" in low:
            return "Fix search query/index error; then retry semantic_search."
    if "timed" in low or "timeout" in low:
        return "Transient-style text remaining after retries—simplify the call or check service."
    if name == "read_file":
        return "Verify file exists and path is sandboxed; use list_dir if unsure."
    return "Read summary, adjust arguments, then retry or switch tools; avoid identical repeats."


def build_tool_failure_record(
    *,
    tool: str,
    content: str,
    head: int = 240,
    tail: int = 120,
) -> dict[str, Any] | None:
    """
    单条工具结果 → 失败记录；成功（ok）返回 None。

    字段：tool / error_class / summary / hint。
    """
    name = (tool or "").strip() or "unknown"
    text = str(content if content is not None else "")
    klass = classify_tool_outcome(text, name)
    if klass == "ok":
        return None
    summary = truncate_failure_text(text, head=head, tail=tail)
    if not summary:
        summary = f"error: empty failure body from {name}"
    return {
        "tool": name,
        "error_class": klass,
        "summary": summary,
        "hint": hint_for_tool_failure(name, summary, klass),
    }


def build_tool_failure_records(
    tool_messages: Sequence[BaseMessage] | None,
    *,
    head: int = 240,
    tail: int = 120,
) -> list[dict[str, Any]]:
    """
    从本轮消息中收集工具失败摘要（只处理 ToolMessage）。

    非失败结果跳过；顺序与输入中 ToolMessage 出现顺序一致。
    """
    out: list[dict[str, Any]] = []
    for msg in tool_messages or []:
        if not isinstance(msg, ToolMessage):
            continue
        name = str(getattr(msg, "name", "") or "")
        rec = build_tool_failure_record(
            tool=name,
            content=str(msg.content or ""),
            head=head,
            tail=tail,
        )
        if rec is not None:
            out.append(rec)
    return out


def format_tool_failed_block(records: Sequence[dict[str, Any]] | None) -> str:
    """
    把失败记录收成 reason 用的 ``[tool_failed]`` 文本块；无记录返回空串。

    E3 将拼进 next_prompt；E1 先提供纯函数，便于单测。
    """
    rows = [r for r in (records or []) if isinstance(r, dict)]
    if not rows:
        return ""
    lines: list[str] = ["[tool_failed]"]
    for r in rows:
        lines.append(
            f"tool={r.get('tool') or '?'} class={r.get('error_class') or '?'}"
        )
        summary = str(r.get("summary") or "").strip()
        if summary:
            lines.append(f"summary={summary}")
        hint = str(r.get("hint") or "").strip()
        if hint:
            lines.append(f"hint={hint}")
    return "\n".join(lines)
