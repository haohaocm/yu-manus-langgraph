"""READ-BEFORE-EDIT：修改 / 覆盖已存在文件前，要求本轮已读过（或自己写过）该文件，防止盲写；
RBE-STALE：且读 / 写之后文件没被 run_shell 或外部改过（比对工具结果里的 ``sha=`` 指纹）；
S5-T3 RBE-RELAX（试验开关，默认关闭）：仅对未读过且加锁复核唯一精确命中的 ``str_replace`` 放行。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Sequence

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings, get_settings
from app.tools.file_fingerprint import fingerprint_bytes, fingerprint_file, parse_sha_field
from app.tools.fs_write import register_rbe_expected_sha
from app.tools.path_lock import locked_write
from app.tools.path_sandbox import resolve_safe

# 受守卫约束的写入工具（会改动已有内容）
_EDIT_TOOLS = frozenset({"write_file", "str_replace"})
# 算作「看过文件内容」的结构化读取工具；run_shell 里的 cat 等不解析（shell 语法不可靠）
_READ_TOOLS = frozenset({"read_file"})

BLOCK_PREFIX = "error: read_before_edit:"
# 过期拦截文案里的固定片段（评测据此区分「没读」与「读后被改」）
STALE_MARKER = "changed since you last read or wrote it"


def _norm_path(raw: object, root: Path) -> Path | None:
    """把模型给的路径归一为工作区内绝对路径；空路径、越界或非法路径返回 ``None``（不参与守卫判断）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return resolve_safe(text, root=root)
    except Exception:  # noqa: BLE001 — 越界等由写入工具自身拒绝，守卫不重复处理
        return None


def _calls_by_id(messages: Sequence[Any]) -> dict[str, tuple[str, dict]]:
    """收集消息里所有 tool_call：``id → (工具名, 参数)``，供把 ToolMessage 对回调用参数。"""
    out: dict[str, tuple[str, dict]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls or []:
                cid = str(call.get("id") or "")
                if cid:
                    args = call.get("args") or {}
                    out[cid] = (str(call.get("name") or ""), args if isinstance(args, dict) else {})
    return out


def _last_fingerprints(turn_messages: Sequence[Any], root: Path) -> dict[Path, str | None]:
    """
    本轮「模型已知内容」的文件 → 最后一次已知的内容指纹。

    按消息顺序扫描：``read_file`` 成功（结果不以 error 开头）或 ``write_file`` / ``str_replace``
    成功（结果以 ok 开头）都算一次「已知」，取结果首行的 ``sha=``；后出现的覆盖先出现的。
    结果里没有 ``sha=``（旧格式等）时值为 ``None``，表示已知但无法判断是否过期。
    """
    calls = _calls_by_id(turn_messages)
    known: dict[Path, str | None] = {}
    for msg in turn_messages:
        if not isinstance(msg, ToolMessage):
            continue
        name, args = calls.get(str(msg.tool_call_id or ""), (str(msg.name or ""), {}))
        name = str(msg.name or "").strip() or name
        text = str(msg.content or "")
        head = text.lstrip().lower()
        if name in _READ_TOOLS:
            if head.startswith("error"):
                continue
            raw = args.get("path")
        elif name in _EDIT_TOOLS:
            if not head.startswith("ok"):
                continue
            raw = args.get("path")
            if not str(raw or "").strip():
                m = re.search(r"path=(\S+)", text)
                raw = m.group(1) if m else ""
        else:
            continue
        p = _norm_path(raw, root)
        if p is not None:
            known[p] = parse_sha_field(text)
    return known


def _try_relax_unique_str_replace(
    target: Path,
    args: dict[str, Any],
    settings: Settings,
) -> tuple[bool, str, str | None]:
    """
    S5-T3 RBE-RELAX 加锁预检：仅在 ``replace_all=False`` 且 ``old`` 在当前文件中恰好唯一精确命中 1 次时放行。

    返回 ``(是否放行, 拒绝原因, 预检指纹)``。加写锁读取并登记指纹，确保后续落盘前能检测并发改写。
    """
    if bool(args.get("replace_all", False)):
        return False, "replace_all=true is not eligible for RBE-RELAX", None
    old = args.get("old")
    if not isinstance(old, str) or not old:
        return False, "old must be a non-empty string for RBE-RELAX", None

    with locked_write([target], settings=settings):
        if not target.is_file():
            return False, "target is not a regular file", None
        try:
            raw = target.read_bytes()
        except OSError as exc:
            return False, f"cannot read target: {exc}", None
        if b"\x00" in raw[:8000]:
            return False, "binary file is not eligible for RBE-RELAX", None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return False, "non-UTF-8 file is not eligible for RBE-RELAX", None

        count = text.count(old)
        if count != 1:
            return False, f"expected 1 exact match for RBE-RELAX, found {count}", None
        sha = fingerprint_bytes(raw)
        register_rbe_expected_sha(target, sha)
        return True, "", sha


def block_unread_edits(
    state: dict,
    *,
    turn_messages: Sequence[Any],
    root: Path,
    settings: Settings | None = None,
) -> tuple[dict, list[ToolMessage], list[str]]:
    """
    摘掉末条 AIMessage 里「改动本轮未读过的已存在文件」的 ``str_replace`` / ``write_file`` 调用。

    判定（对每个写入调用）：
    - 目标不存在（新建）→ 放行；
    - 本轮没成功读过也没成功写过：
      - 若试验开关 ``read_before_edit_relax_unique_str_replace`` 开启且为 ``str_replace(replace_all=False)``：
        加锁复核当前文件恰好唯一精确命中 1 次并登记预期指纹后放行；否则拦截（重复命中/未命中均不放行）；
      - ``write_file``（整文件覆盖）或开关关闭 → 强制拦截；
    - 本轮已知但 ``read_before_edit_stale_check`` 开且指纹已变化 → 强制拦截（RBE-STALE，绝不放宽）；
    - 其余放行。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "read_before_edit_enabled", True)):
        return state, [], []

    messages = list(state.get("messages") or [])
    if not messages or not isinstance(messages[-1], AIMessage):
        return state, [], []
    last = messages[-1]
    calls = list(last.tool_calls or [])
    if not any(str(c.get("name") or "") in _EDIT_TOOLS for c in calls):
        return state, [], []

    prior = [m for m in turn_messages if m is not last]
    known = _last_fingerprints(prior, root)
    check_stale = bool(getattr(s, "read_before_edit_stale_check", True))
    relax_unique = bool(getattr(s, "read_before_edit_relax_unique_str_replace", False))
    kept: list = []
    blocked_msgs: list[ToolMessage] = []
    blocked_paths: list[str] = []
    for call in calls:
        name = str(call.get("name") or "")
        if name not in _EDIT_TOOLS:
            kept.append(call)
            continue
        args = call.get("args") or {}
        raw = str(args.get("path") or "") if isinstance(args, dict) else ""
        target = _norm_path(raw, root)
        if target is None or not target.exists():
            kept.append(call)
            continue
        if target not in known:
            if relax_unique and name == "str_replace" and isinstance(args, dict):
                ok_relax, detail, _ = _try_relax_unique_str_replace(target, args, s)
                if ok_relax:
                    kept.append(call)
                    continue
                reason = (
                    f"{BLOCK_PREFIX} {raw} exists but was not read in this turn "
                    f"(RBE-RELAX rejected: {detail}); "
                    "call read_file on it first, then retry the edit based on its real content."
                )
            else:
                reason = (
                    f"{BLOCK_PREFIX} {raw} exists but was not read in this turn; "
                    "call read_file on it first, then retry the edit based on its real content."
                )
        else:
            expected = known[target]
            if not check_stale or expected is None or fingerprint_file(target) == expected:
                kept.append(call)
                continue
            reason = (
                f"{BLOCK_PREFIX} {raw} {STALE_MARKER} (e.g. by run_shell or an outside edit); "
                "call read_file on it again, then retry the edit based on its current content."
            )
        blocked_paths.append(raw)
        blocked_msgs.append(
            ToolMessage(
                content=reason,
                name=name,
                tool_call_id=str(call.get("id") or "blocked"),
            )
        )

    if not blocked_msgs:
        return state, [], []
    new_state = dict(state)
    new_state["messages"] = [*messages[:-1], last.model_copy(update={"tool_calls": kept})]
    return new_state, blocked_msgs, blocked_paths


__all__ = ["BLOCK_PREFIX", "STALE_MARKER", "block_unread_edits"]
