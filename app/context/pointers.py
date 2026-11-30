"""可回查线索（Pointer）：只记「去哪读」，不写原文、不装投影。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from langchain_core.messages import AIMessage, ToolMessage

from app.context.window import Turn

# 工具长结果落盘回馈中的 path= 行
_PATH_LINE = re.compile(r"(?m)^path=(.+)$")
# 文中偶发的相对路径提示（保守，仅匹配 artifacts/ 前缀）
_ARTIFACTS_PATH = re.compile(r"(artifacts/[^\s\]\"']+)")


@dataclass(frozen=True)
class Pointer:
    """
    一条可回查地址（recoverable pointer）。

    只描述「旧内容在哪」，不含全文。常见 ``kind``：
    - ``tool_output``：工具长结果落盘文件
    - ``write_target``：write_file / str_replace 写过的工作区路径
    - ``turn``：无独立文件时，仅用 hint 提醒该回合曾发生过什么
    - ``event_log``：指向 event log 下标（可选，由调用方填）
    """

    kind: str
    hint: str = ""
    path: str | None = None
    run_id: str | None = None
    event_index: int | None = None
    turn_id: int | None = None

    def to_line(self) -> str:
        """格式化成投影里一行可读线索。"""
        parts = [f"[{self.kind}]"]
        if self.path:
            parts.append(f"path={self.path}")
        if self.event_index is not None:
            parts.append(f"event_index={self.event_index}")
        if self.turn_id is not None:
            parts.append(f"turn={self.turn_id}")
        if self.run_id:
            parts.append(f"run_id={self.run_id}")
        if self.hint:
            parts.append(f"— {self.hint}")
        return " ".join(parts)


def _extract_persisted_path(text: str) -> str | None:
    """从 ToolMessage 文本中解析落盘回馈的 ``path=...``。"""
    if not text:
        return None
    m = _PATH_LINE.search(text)
    if m:
        return m.group(1).strip()
    if "[tool_result_persisted]" in text:
        m2 = _ARTIFACTS_PATH.search(text)
        if m2:
            return m2.group(1).strip()
    return None


def _tool_names_from_ai(ai: AIMessage) -> list[str]:
    """从 AIMessage.tool_calls 取出工具名列表。"""
    names: list[str] = []
    for tc in ai.tool_calls or []:
        if isinstance(tc, dict):
            names.append(str(tc.get("name") or "?"))
        else:
            names.append(str(getattr(tc, "name", None) or "?"))
    return names


def _write_paths_from_ai(ai: AIMessage) -> list[str]:
    """从写文件类 tool_calls 的 args.path 收集目标路径。"""
    paths: list[str] = []
    for tc in ai.tool_calls or []:
        if isinstance(tc, dict):
            name = str(tc.get("name") or "")
            args = tc.get("args") or {}
        else:
            name = str(getattr(tc, "name", "") or "")
            args = getattr(tc, "args", None) or {}
        if name not in {"write_file", "str_replace"}:
            continue
        if isinstance(args, dict):
            p = args.get("path")
            if p:
                paths.append(str(p))
    return paths


def _hint_for_turn(turn: Turn, *, max_chars: int = 80) -> str:
    """为无落盘路径的回合生成短 hint（截断，不编造）。"""
    ai = turn.ai
    names = _tool_names_from_ai(ai)
    name_part = ",".join(names) if names else "no-tool"
    thought = (ai.content or "").strip().replace("\n", " ")
    if len(thought) > max_chars:
        thought = thought[: max_chars - 1] + "…"
    tool_bits: list[str] = []
    for msg in turn.messages[1:]:
        if isinstance(msg, ToolMessage):
            body = (msg.content or "").strip().replace("\n", " ")
            if len(body) > max_chars:
                body = body[: max_chars - 1] + "…"
            tool_bits.append(f"{msg.name or 'tool'}:{body}")
    extra = " | ".join(tool_bits)
    if thought and extra:
        return f"tools=[{name_part}] think={thought} result={extra}"
    if extra:
        return f"tools=[{name_part}] result={extra}"
    return f"tools=[{name_part}] think={thought or '(empty)'}"


def build_pointers(
    older_turns: list[Turn],
    *,
    max_pointers: int = 20,
    run_id: str | None = None,
) -> list[Pointer]:
    """
    从被挤出近窗的 ``older`` 回合生成 Pointer 列表（地址簿）。

    优先提取工具落盘回馈中的 path、以及 write_file 目标 path；否则退化为 ``kind=turn`` 的 hint。
    同 path 去重；总数不超过 ``max_pointers``（先到先得，从更早回合扫起）。
    不写入磁盘、不更新 EventLog、不组装完整投影。
    """
    if max_pointers <= 0 or not older_turns:
        return []

    out: list[Pointer] = []
    seen_paths: set[str] = set()

    def _try_add(p: Pointer) -> bool:
        if len(out) >= max_pointers:
            return False
        if p.path:
            if p.path in seen_paths:
                return True
            seen_paths.add(p.path)
        out.append(p)
        return len(out) < max_pointers

    for turn in older_turns:
        if len(out) >= max_pointers:
            break
        for wpath in _write_paths_from_ai(turn.ai):
            if not _try_add(
                Pointer(
                    kind="write_target",
                    path=wpath,
                    turn_id=turn.index,
                    run_id=run_id,
                    hint=f"turn {turn.index} wrote via tool",
                )
            ):
                break
        if len(out) >= max_pointers:
            break

        found_file = False
        for msg in turn.messages[1:]:
            if not isinstance(msg, ToolMessage):
                continue
            text = str(msg.content or "")
            path = _extract_persisted_path(text)
            if path:
                found_file = True
                if not _try_add(
                    Pointer(
                        kind="tool_output",
                        path=path,
                        turn_id=turn.index,
                        run_id=run_id,
                        hint=f"tool={msg.name or '?'} persisted output",
                    )
                ):
                    break
        if len(out) >= max_pointers:
            break

        if not found_file and not _write_paths_from_ai(turn.ai):
            if not _try_add(
                Pointer(
                    kind="turn",
                    turn_id=turn.index,
                    run_id=run_id,
                    hint=_hint_for_turn(turn),
                )
            ):
                break

    return out


def format_pointers_block(pointers: list[Pointer]) -> str:
    """把 Pointer 列表格式成可塞进投影的 Markdown 小块。"""
    if not pointers:
        return ""
    lines = [
        "## Recoverable pointers",
        "Earlier turns left the recent window. Full text is NOT below;",
        "use read_file / grep on path when you need details. Do not invent.",
    ]
    for p in pointers:
        lines.append(f"- {p.to_line()}")
    return "\n".join(lines)
