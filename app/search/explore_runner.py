"""
Explore 小 Agent 运行器：同进程、独立 messages 的只读 ReAct，结束后产出 ExploreReport。

E4：同一轮多个 tool_calls 可在 ``explore_parallel_search=true`` 时并行执行（默认串行）。
不把中间 ToolMessage 写回主图 state；仅返回报告对象。
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool

from app.config import get_settings
from app.search.explore_report import ExploreReport
from app.search.explore_tools_readonly import (
    assert_explore_tools_readonly,
    load_explore_readonly_tools,
)

_EXPLORE_SYSTEM = """You are a read-only codebase explore agent.
Use ONLY the provided tools: semantic_search (search index) and read_file.
Do NOT invent file contents. Prefer search then read hits.
When you have enough evidence, stop calling tools and reply with a short plain-text note.
"""

_SUMMARY_SYSTEM = """You compress an explore transcript into a JSON report for the main agent.
Reply with ONLY a JSON object, no markdown:
{
  "summary": "concise findings in the user's language",
  "paths": ["relative/or/workspace paths mentioned"],
  "uncertainties": ["what is still unclear"],
  "notes": "optional short debug note"
}
Keep summary under 800 characters. paths: unique, most relevant first.
"""

_PATH_RE = re.compile(
    r"(?:path[=:\s]+)?([A-Za-z0-9_./\\-]+\.(?:py|md|txt|json|yml|yaml|java|ts|tsx|js|go))",
    re.IGNORECASE,
)


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出中取出第一个 JSON 对象。"""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _paths_from_text(text: str) -> list[str]:
    """从工具输出或正文里启发式抽出文件路径。"""
    found: list[str] = []
    seen: set[str] = set()
    for m in _PATH_RE.finditer(text or ""):
        p = m.group(1).replace("\\", "/")
        if p not in seen:
            seen.add(p)
            found.append(p)
    return found


def _invoke_one_tool_call(
    tc: Any,
    tools_by_name: dict[str, BaseTool],
) -> ToolMessage:
    """执行单次 tool_call，失败时返回 error 内容（不抛到外层）。"""
    name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "")
    args = tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", {}) or {}
    tid = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", "")
    tool = tools_by_name.get(str(name))
    if tool is None:
        content = f"error: unknown tool {name!r}"
    else:
        try:
            content = str(tool.invoke(args))
        except Exception as exc:  # noqa: BLE001 — 单步失败不中断整次探索
            content = f"error: {exc}"
    return ToolMessage(content=content, tool_call_id=str(tid or name))


def _execute_tool_calls(
    ai: AIMessage,
    tools_by_name: dict[str, BaseTool],
    *,
    parallel: bool = False,
) -> list[ToolMessage]:
    """
    执行本轮 tool_calls，返回与调用顺序一致的 ToolMessage 列表。

    parallel=False（默认）：串行。parallel=True 且调用数>1：线程池并行，再按原序汇总。
    """
    calls = list(ai.tool_calls or [])
    if not calls:
        return []

    if not parallel or len(calls) == 1:
        return [_invoke_one_tool_call(tc, tools_by_name) for tc in calls]

    results: list[ToolMessage | None] = [None] * len(calls)
    workers = min(8, len(calls))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(_invoke_one_tool_call, tc, tools_by_name): idx
            for idx, tc in enumerate(calls)
        }
        for fut in as_completed(future_map):
            idx = future_map[fut]
            try:
                results[idx] = fut.result()
            except Exception as exc:  # noqa: BLE001
                tc = calls[idx]
                tid = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", "")
                name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "")
                results[idx] = ToolMessage(
                    content=f"error: parallel_fail:{exc}",
                    tool_call_id=str(tid or name),
                )
    return [m for m in results if m is not None]


def _report_from_summary_obj(obj: dict[str, Any], *, fallback_paths: list[str]) -> ExploreReport:
    """把摘要 JSON 收成 ExploreReport。"""
    summary = str(obj.get("summary") or "").strip()
    paths_raw = obj.get("paths") or []
    paths: list[str] = []
    if isinstance(paths_raw, list):
        for p in paths_raw:
            s = str(p).strip()
            if s and s not in paths:
                paths.append(s)
    for p in fallback_paths:
        if p not in paths:
            paths.append(p)
    unc_raw = obj.get("uncertainties") or []
    uncertainties = [str(u).strip() for u in unc_raw if str(u).strip()] if isinstance(unc_raw, list) else []
    notes = str(obj.get("notes") or "").strip()
    return ExploreReport(
        summary=summary or "（探索结束，无摘要）",
        paths=paths,
        uncertainties=uncertainties,
        notes=notes,
    )


def _fallback_report(messages: list[BaseMessage], *, reason: str) -> ExploreReport:
    """摘要解析失败时：用路径启发式 + 末条 AI 文本凑报告。"""
    blob = "\n".join(str(getattr(m, "content", "") or "") for m in messages)
    paths = _paths_from_text(blob)
    last_ai = ""
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not (m.tool_calls or []):
            last_ai = str(m.content or "").strip()
            break
    return ExploreReport(
        summary=last_ai[:800] if last_ai else "探索结束（摘要解析失败，见 notes）",
        paths=paths,
        uncertainties=["summary_parse_incomplete"],
        notes=reason,
    )


def run_explore(
    goal: str,
    model: BaseChatModel,
    *,
    tools: list[BaseTool] | None = None,
    max_steps: int | None = None,
    parallel_search: bool | None = None,
) -> ExploreReport:
    """
    运行只读 Explore 小 Agent：独立 messages 上 ReAct，结束后 JSON 总结为 ExploreReport。

    - tools 默认仅 read_file + semantic_search；传入时仍须落在只读白名单。
    - max_steps 默认读配置 ``explore_max_steps``（计划默认 8）。
    - parallel_search 默认读 ``explore_parallel_search``（默认 false）；为 true 时同一轮多 tool_calls 并行。
    - 返回报告；调用方负责写入主 state（E2），本函数不改主图 messages。
    """
    text = (goal or "").strip()
    if not text:
        return ExploreReport.empty(notes="empty_goal")

    tool_list = list(tools) if tools is not None else load_explore_readonly_tools()
    assert_explore_tools_readonly(tool_list)
    tools_by_name = {t.name: t for t in tool_list}

    settings = get_settings()
    limit = int(max_steps if max_steps is not None else getattr(settings, "explore_max_steps", 8) or 8)
    limit = max(1, limit)
    use_parallel = (
        bool(parallel_search)
        if parallel_search is not None
        else bool(getattr(settings, "explore_parallel_search", False))
    )

    llm = model.bind_tools(tool_list)
    messages: list[BaseMessage] = [
        SystemMessage(content=_EXPLORE_SYSTEM),
        HumanMessage(content=f"Explore goal:\n{text}"),
    ]

    for _step in range(1, limit + 1):
        ai: AIMessage = llm.invoke(messages)
        messages.append(ai)
        calls = ai.tool_calls or []
        if not calls:
            break
        for tm in _execute_tool_calls(ai, tools_by_name, parallel=use_parallel):
            messages.append(tm)

    fallback_paths = _paths_from_text(
        "\n".join(str(getattr(m, "content", "") or "") for m in messages)
    )

    try:
        summary_ai = model.invoke(
            [
                SystemMessage(content=_SUMMARY_SYSTEM),
                HumanMessage(
                    content=(
                        "Explore goal:\n"
                        f"{text}\n\n"
                        "Transcript (tool results may be truncated in your view — "
                        "use paths you saw):\n"
                        + _transcript_preview(messages)
                        + "\n\nReturn JSON report now."
                    )
                ),
            ]
        )
        content = getattr(summary_ai, "content", None)
        if not isinstance(content, str):
            content = str(content or "")
        obj = _extract_json_object(content)
        if obj is None:
            return _fallback_report(messages, reason="summary_parse_fail")
        return _report_from_summary_obj(obj, fallback_paths=fallback_paths)
    except Exception as exc:  # noqa: BLE001
        err = str(exc).replace("\n", " ")[:120]
        return _fallback_report(messages, reason=f"summary_error:{err}")


def _transcript_preview(messages: list[BaseMessage], *, max_chars: int = 6000) -> str:
    """把探索轨迹压成给摘要模型的短文本（截断防爆）。"""
    parts: list[str] = []
    for m in messages:
        role = type(m).__name__
        body = str(getattr(m, "content", "") or "")
        if isinstance(m, AIMessage) and (m.tool_calls or []):
            names = []
            for tc in m.tool_calls:
                n = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "?")
                names.append(str(n))
            parts.append(f"[{role} tools={names}] {body[:200]}")
        else:
            parts.append(f"[{role}] {body[:800]}")
    blob = "\n".join(parts)
    if len(blob) > max_chars:
        return blob[: max_chars - 20] + "\n...[truncated]"
    return blob
