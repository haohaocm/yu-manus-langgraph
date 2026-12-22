"""
STEP-STOP T1：任务级 AI 完成裁判（completion judge）。

分工：规则管硬事实（有没有成功写入、测试 / 验证退出码），本模块只管语义——
对照题目原文与改动后的文件内容，判断「题目要求是否全部覆盖」。

由 ``verify_task`` 节点在规则门禁通过后调用；模型输出坏掉或调用报错时返回
``source="fallback"``，调用方按规则结论放行，不让裁判故障卡住任务。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

_WRITE_TOOLS = frozenset({"write_file", "str_replace"})

_SYSTEM_PROMPT = (
    "你是代码任务的完成度审查员（completion judge）。"
    "只判断：按题目原文，下面列出的改动后文件内容是否已经满足题目的**每一条**要求。\n"
    "规则：\n"
    "1. 不评价代码风格、命名、是否最优；只看要求有没有做到。\n"
    "2. 题目没要求的事情不算缺失；不要臆造额外要求。\n"
    "3. 只有能指出题目里某条具体要求没做到时，才判 done=false，并在 missing 里逐条写出缺了什么。\n"
    "4. 只输出一个 JSON 对象，不要任何其它文字："
    '{"done": true 或 false, "missing": ["缺失的具体要求", ...], "reason": "一句话理由"}'
)


@dataclass(frozen=True)
class CompletionVerdict:
    """AI 完成裁判结论；``source="fallback"`` 表示未得到可用结论（调用方按规则放行）。"""

    done: bool
    missing: tuple[str, ...] = ()
    reason: str = ""
    source: str = "llm"
    raw: str = ""

    def as_dict(self) -> dict[str, Any]:
        """写入 state / 日志的字典。"""
        return {
            "done": bool(self.done),
            "missing": list(self.missing),
            "reason": self.reason,
            "source": self.source,
        }


def _fallback(reason: str, raw: str = "") -> CompletionVerdict:
    """构造回退结论：done=True，交给规则结论决定。"""
    return CompletionVerdict(True, (), reason, source="fallback", raw=raw[:300])


def parse_completion_judge_output(text: str) -> CompletionVerdict | None:
    """
    解析裁判输出：容忍 ```json 代码块与前后杂字，取第一个 JSON 对象。

    ``done`` 必须是布尔值；解析失败返回 ``None``。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("done"), bool):
        return None
    missing_raw = data.get("missing") or []
    if isinstance(missing_raw, str):
        missing_raw = [missing_raw]
    missing = tuple(str(x).strip() for x in missing_raw if str(x).strip())
    return CompletionVerdict(
        bool(data["done"]),
        missing,
        str(data.get("reason") or "").strip(),
        source="llm",
        raw=raw[:300],
    )


def _tool_names_by_call_id(messages: Sequence[Any]) -> dict[str, tuple[str, dict]]:
    """tool_call_id → (工具名, 参数)。"""
    out: dict[str, tuple[str, dict]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls or []:
                cid = str(call.get("id") or "")
                if cid:
                    args = call.get("args") or {}
                    out[cid] = (str(call.get("name") or ""), args if isinstance(args, dict) else {})
    return out


def changed_paths(turn_messages: Sequence[Any]) -> list[str]:
    """本轮成功写入（write_file / str_replace 返回 ok）的文件路径，按首次出现顺序去重。"""
    calls = _tool_names_by_call_id(turn_messages)
    seen: list[str] = []
    for msg in turn_messages:
        if not isinstance(msg, ToolMessage):
            continue
        name, args = calls.get(str(msg.tool_call_id or ""), (str(msg.name or ""), {}))
        name = str(msg.name or "").strip() or name
        if name not in _WRITE_TOOLS:
            continue
        if not str(msg.content or "").lstrip().lower().startswith("ok"):
            continue
        path = str(args.get("path") or "").strip()
        if not path:
            m = re.search(r"path=(\S+)", str(msg.content or ""))
            path = m.group(1) if m else ""
        if path and path not in seen:
            seen.append(path)
    return seen


def _last_shell_tail(turn_messages: Sequence[Any], lines: int = 15) -> str:
    """本轮最后一次 run_shell 结果的首行 + 末尾若干行（验证证据摘要）。"""
    for msg in reversed(list(turn_messages)):
        if isinstance(msg, ToolMessage) and str(msg.name or "") == "run_shell":
            text = str(msg.content or "").strip().splitlines()
            if not text:
                return ""
            head, tail = text[0], text[1:][-lines:]
            return "\n".join([head, *tail])
    return ""


def _read_excerpt(root: Path | None, rel: str, limit: int) -> str:
    """读工作区内文件的前 ``limit`` 个字符；越界 / 读不到返回说明文字。"""
    if root is None or limit <= 0:
        return "(未读取)"
    try:
        target = (root / rel).resolve()
        target.relative_to(root.resolve())
        text = target.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return "(文件不存在或不可读)"
    if len(text) > limit:
        return text[:limit] + f"\n... (截断，原文 {len(text)} 字符)"
    return text


def build_completion_judge_messages(
    *,
    task_text: str,
    turn_messages: Sequence[Any],
    workspace_root: Path | None,
    max_chars: int = 6000,
) -> list:
    """
    组装裁判输入：题目原文 + 本轮改动文件的当前内容 + 最后一次验证输出摘要。

    文件内容按 ``max_chars`` 总预算平均分配（适配本地 8K 窗口）。
    """
    paths = changed_paths(turn_messages)
    shell = _last_shell_tail(turn_messages)
    budget = max(400, int(max_chars) - len(task_text) - len(shell))
    per_file = budget // max(1, len(paths)) if paths else 0
    files_block = (
        "\n\n".join(
            f"### {p}\n```\n{_read_excerpt(workspace_root, p, per_file)}\n```" for p in paths
        )
        or "(本轮没有成功写入的文件)"
    )
    human = (
        f"## 题目原文\n{task_text.strip()}\n\n"
        f"## 本轮改动后的文件内容\n{files_block}\n\n"
        f"## 最后一次命令输出（验证证据）\n{shell or '(无)'}\n\n"
        "请按要求只输出 JSON。"
    )
    return [SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=human)]


def run_completion_judge(
    model: BaseChatModel | None,
    *,
    task_text: str,
    turn_messages: Sequence[Any],
    workspace_root: Path | None,
    max_chars: int = 6000,
) -> CompletionVerdict:
    """
    调模型判断任务是否完成；模型缺失 / 调用报错 / 输出不可解析时返回回退结论（done=True）。
    """
    if model is None:
        return _fallback("completion judge model unavailable")
    messages = build_completion_judge_messages(
        task_text=task_text,
        turn_messages=turn_messages,
        workspace_root=workspace_root,
        max_chars=max_chars,
    )
    try:
        reply = model.invoke(messages)
    except Exception as exc:  # noqa: BLE001 — 裁判故障不能卡住任务
        return _fallback(f"completion judge error: {type(exc).__name__}: {exc}"[:300])
    content = reply.content if isinstance(reply.content, str) else str(reply.content)
    verdict = parse_completion_judge_output(content)
    if verdict is None:
        return _fallback("completion judge output unparseable", raw=content)
    return verdict
