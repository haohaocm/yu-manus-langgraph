"""
工具批调度：分类 / 路径冲突 / 切批（路径感知并行 · S1+S2）。

纯函数：不执行工具、不写盘。S3 再接入 ``make_tools_node``。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.tools.path_sandbox import PathSandboxError, resolve_safe


class ToolKind(str, Enum):
    """工具副作用类别（用于调度，不是按文件名分类）。"""

    READ = "read"
    SEARCH = "search"
    WRITE = "write"
    SHELL = "shell"
    CONTROL = "control"
    MCP = "mcp"
    UNKNOWN = "unknown"


# 按副作用分组的工具名（与 HITL / loader 常用名对齐）
_READ_TOOLS = frozenset({"read_file", "list_dir", "grep", "workspace_info"})
_SEARCH_TOOLS = frozenset({"semantic_search", "explore_codebase"})
_WRITE_TOOLS = frozenset({"write_file", "str_replace"})
_SHELL_TOOLS = frozenset({"run_shell"})
_CONTROL_TOOLS = frozenset({"terminate", "add", "echo"})
_MCP_TOOLS = frozenset(
    {
        "mcp_call",
        "mcp_call_many",
        "mcp_list_tools",
        "mcp_tool_schema",
    }
)


@dataclass(frozen=True)
class ToolCallClass:
    """
    单次 tool_call 的调度分类结果。

    - kind：副作用类别
    - raw_paths：从参数抽出的逻辑路径（未 resolve）
    - resolved_paths：沙箱内绝对路径；无法解析的不进入此列表
    - unresolved_paths：resolve 失败的原始路径（走保守策略）
    - broad_read：宽读（检索类无单文件锚点）
    """

    name: str
    kind: ToolKind
    raw_paths: tuple[str, ...] = ()
    resolved_paths: tuple[Path, ...] = ()
    unresolved_paths: tuple[str, ...] = ()
    broad_read: bool = False


def classify_tool_name(name: str) -> ToolKind:
    """
    仅按工具名归类副作用种类。

    未知名称 → ``UNKNOWN``（调度时保守处理）。
    """
    n = (name or "").strip()
    if n in _READ_TOOLS:
        return ToolKind.READ
    if n in _SEARCH_TOOLS:
        return ToolKind.SEARCH
    if n in _WRITE_TOOLS:
        return ToolKind.WRITE
    if n in _SHELL_TOOLS:
        return ToolKind.SHELL
    if n in _CONTROL_TOOLS:
        return ToolKind.CONTROL
    if n in _MCP_TOOLS:
        return ToolKind.MCP
    return ToolKind.UNKNOWN


def extract_paths(name: str, args: Mapping[str, Any] | None = None) -> list[str]:
    """
    从工具参数抽出逻辑路径字符串（不 resolve）。

    - write/read/list/str_replace：``path``
    - grep：``path``（目录或文件）
    - shell：不解析 command，返回空列表
    - search/control/mcp：通常无单文件路径，返回空列表
    """
    args = args or {}
    n = (name or "").strip()
    kind = classify_tool_name(n)

    if kind in {ToolKind.SHELL, ToolKind.CONTROL, ToolKind.MCP, ToolKind.UNKNOWN}:
        return []

    if kind == ToolKind.SEARCH:
        # 检索一般为仓级宽读；若将来参数带 path 再扩展
        for key in ("path", "root", "directory"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                return [val.strip()]
        return []

    # read / write
    path = args.get("path")
    if isinstance(path, str) and path.strip():
        return [path.strip()]
    return []


def normalize_paths(
    paths: list[str] | tuple[str, ...],
    *,
    root: Path | None = None,
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """
    将逻辑路径 resolve 到工作根内。

    返回 ``(resolved, unresolved)``：成功进前者；``PathSandboxError`` 等进后者。
    """
    resolved: list[Path] = []
    unresolved: list[str] = []
    for raw in paths:
        text = (raw or "").strip()
        if not text:
            unresolved.append(raw if raw is not None else "")
            continue
        try:
            resolved.append(resolve_safe(text, root=root))
        except PathSandboxError:
            unresolved.append(text)
    return tuple(resolved), tuple(unresolved)


def classify_tool_call(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    root: Path | None = None,
) -> ToolCallClass:
    """
    对一次工具调用做完整调度分类：kind + 路径 + 宽读标记。

    不执行工具。``unresolved_paths`` 非空时，后续 ``can_parallel`` 应保守。
    """
    n = (name or "").strip()
    kind = classify_tool_name(n)
    raw = extract_paths(n, args)
    resolved, unresolved = normalize_paths(raw, root=root)

    broad = False
    if kind == ToolKind.SEARCH and not raw:
        broad = True
    if kind in {ToolKind.SHELL, ToolKind.MCP, ToolKind.UNKNOWN}:
        # 无精确路径，调度层视为需保守隔离
        broad = False

    return ToolCallClass(
        name=n,
        kind=kind,
        raw_paths=tuple(raw),
        resolved_paths=resolved,
        unresolved_paths=unresolved,
        broad_read=broad,
    )


# ---------------------------------------------------------------------------
# S2：路径冲突、可否并行、贪心切批
# ---------------------------------------------------------------------------

_ISOLATING_KINDS = frozenset(
    {ToolKind.SHELL, ToolKind.MCP, ToolKind.UNKNOWN}
)


def paths_conflict(a: Path, b: Path) -> bool:
    """
    判断两绝对路径是否调度冲突。

    同一路径，或一方为另一方的祖先目录（写文件 vs list 父目录）→ True。
    """
    try:
        ar = a.resolve()
        br = b.resolve()
    except OSError:
        return True
    if ar == br:
        return True
    try:
        ar.relative_to(br)
        return True
    except ValueError:
        pass
    try:
        br.relative_to(ar)
        return True
    except ValueError:
        pass
    return False


def _any_path_pair_conflicts(
    paths_a: Sequence[Path], paths_b: Sequence[Path]
) -> bool:
    """两组路径中是否存在任一对冲突。"""
    for pa in paths_a:
        for pb in paths_b:
            if paths_conflict(pa, pb):
                return True
    return False


def _write_vs_readish_conflict(write_c: ToolCallClass, read_c: ToolCallClass) -> bool:
    """
    写与读/列/检索是否路径冲突。

    宽读、写侧无解析路径、读侧无路径（如默认列工作区）→ 保守视为冲突。
    """
    if read_c.broad_read:
        return True
    if not write_c.resolved_paths:
        return True
    if not read_c.resolved_paths:
        return True
    return _any_path_pair_conflicts(write_c.resolved_paths, read_c.resolved_paths)


def can_parallel(a: ToolCallClass, b: ToolCallClass) -> bool:
    """
    两次已分类的工具调用能否放入同一并行批。

    规则见知识文「冲突规则」：shell/mcp/unknown 隔离；写读路径冲突不可并行等。
    """
    if a.kind in _ISOLATING_KINDS or b.kind in _ISOLATING_KINDS:
        return False
    if a.unresolved_paths or b.unresolved_paths:
        return False

    # control：可与只读/检索/control 并行，不可与写并行
    if a.kind == ToolKind.CONTROL and b.kind == ToolKind.WRITE:
        return False
    if b.kind == ToolKind.CONTROL and a.kind == ToolKind.WRITE:
        return False
    if a.kind == ToolKind.CONTROL or b.kind == ToolKind.CONTROL:
        return True

    # 宽检索 vs 写
    if a.kind == ToolKind.WRITE and b.kind == ToolKind.SEARCH and b.broad_read:
        return False
    if b.kind == ToolKind.WRITE and a.kind == ToolKind.SEARCH and a.broad_read:
        return False

    # 两写：路径不冲突才可并行
    if a.kind == ToolKind.WRITE and b.kind == ToolKind.WRITE:
        if not a.resolved_paths or not b.resolved_paths:
            return False
        return not _any_path_pair_conflicts(a.resolved_paths, b.resolved_paths)

    readish = {ToolKind.READ, ToolKind.SEARCH}

    # 写 vs 读列检索
    if a.kind == ToolKind.WRITE and b.kind in readish:
        return not _write_vs_readish_conflict(a, b)
    if b.kind == ToolKind.WRITE and a.kind in readish:
        return not _write_vs_readish_conflict(b, a)

    # 读/检索之间可并行
    if a.kind in readish and b.kind in readish:
        return True

    return False


def _call_name_args(call: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    """从 tool_call 字典取出 name 与 args（兼容 arguments 字段）。"""
    name = str(call.get("name") or call.get("tool") or "").strip()
    raw_args = call.get("args")
    if raw_args is None:
        raw_args = call.get("arguments")
    if not isinstance(raw_args, Mapping):
        raw_args = {}
    return name, raw_args


def plan_batches(
    calls: Sequence[Mapping[str, Any]],
    *,
    root: Path | None = None,
) -> list[list[Mapping[str, Any]]]:
    """
    按原顺序贪心切批：能与当前批全员 ``can_parallel`` 则入批，否则开新批。

    批内可并行；批间严格有序。元素为调用方传入的原 dict（同一对象引用）。
    """
    if not calls:
        return []

    items: list[tuple[Mapping[str, Any], ToolCallClass]] = []
    for call in calls:
        name, args = _call_name_args(call)
        items.append((call, classify_tool_call(name, args, root=root)))

    batches: list[list[tuple[Mapping[str, Any], ToolCallClass]]] = []
    for item in items:
        _call, cl = item
        if not batches:
            batches.append([item])
            continue
        cur = batches[-1]
        if all(can_parallel(cl, other_cl) for _, other_cl in cur):
            cur.append(item)
        else:
            batches.append([item])

    return [[call for call, _ in batch] for batch in batches]


def _tool_call_as_dict(tc: Any) -> dict[str, Any]:
    """把 LangChain tool_call（dict 或对象）收成 name/args/id 字典。"""
    if isinstance(tc, Mapping):
        name = str(tc.get("name") or "")
        args = tc.get("args")
        if args is None:
            args = tc.get("arguments") or {}
        if not isinstance(args, Mapping):
            args = {}
        return {
            "name": name,
            "args": dict(args),
            "id": str(tc.get("id") or ""),
            "type": tc.get("type") or "tool_call",
        }
    name = str(getattr(tc, "name", "") or "")
    args = getattr(tc, "args", None) or getattr(tc, "arguments", None) or {}
    if not isinstance(args, Mapping):
        args = {}
    return {
        "name": name,
        "args": dict(args),
        "id": str(getattr(tc, "id", "") or ""),
        "type": "tool_call",
    }


def _batch_needs_serial(batch: Sequence[Mapping[str, Any]], *, root: Path | None) -> bool:
    """批内若含写/shell/mcp/unknown，则串行（避免 HITL interrupt 进线程池）。"""
    for d in batch:
        cl = classify_tool_call(str(d.get("name") or ""), d.get("args") or {}, root=root)
        if cl.kind in {
            ToolKind.WRITE,
            ToolKind.SHELL,
            ToolKind.MCP,
            ToolKind.UNKNOWN,
        }:
            return True
    return False


def _execute_tool_call(
    tools_by_name: Mapping[str, Any],
    call: Mapping[str, Any],
) -> Any:
    """
    执行单次工具调用，返回 ToolMessage。

    走 ``tools_by_name`` 中的包装工具（含 HITL），不经过 ToolNode.invoke。
    """
    from langchain_core.messages import ToolMessage

    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), Mapping) else {}
    tid = str(call.get("id") or "")
    tool = tools_by_name.get(name)
    if tool is None:
        return ToolMessage(
            content=f"error: unknown tool {name!r}",
            name=name or "unknown",
            tool_call_id=tid or "missing",
        )
    try:
        raw = tool.invoke(dict(args))
        content = raw if isinstance(raw, str) else str(raw)
    except Exception as exc:  # noqa: BLE001 — 普通错误回喂；HITL interrupt 必须上抛
        # GraphInterrupt / 图控制流异常不可吞掉，否则 waiting_hitl 会失效
        try:
            from langgraph.errors import GraphInterrupt

            if isinstance(exc, GraphInterrupt):
                raise
        except ImportError:
            pass
        if type(exc).__name__ in {"GraphInterrupt", "GraphBubbleUp"}:
            raise
        content = f"error: {type(exc).__name__}: {exc}"
    return ToolMessage(content=content, name=name, tool_call_id=tid or "missing")


def invoke_tool_node_path_aware(
    tool_node: Any,
    state: Mapping[str, Any],
    *,
    root: Path | None = None,
    config: Any | None = None,
) -> dict[str, Any]:
    """
    路径感知切批执行：批间顺序；批内只读可线程池并行，含写则串行。

    直接调用 ``tool_node.tools_by_name``（保留 HITL 包装），避免多次
    ``ToolNode.invoke`` 对 LangGraph runtime config 的依赖。
    ``config`` 保留参数以兼容调用方，当前执行路径不强制使用。
    """
    from concurrent.futures import ThreadPoolExecutor
    from langchain_core.messages import AIMessage, ToolMessage

    _ = config  # 兼容签名；直接 tool.invoke 不依赖 RunnableConfig

    messages = list(state.get("messages") or [])
    ai: AIMessage | None = None
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            ai = m
            break
    if ai is None or not ai.tool_calls:
        if config is None:
            return tool_node.invoke(state)
        return tool_node.invoke(state, config)

    call_dicts = [_tool_call_as_dict(tc) for tc in ai.tool_calls]
    batches = plan_batches(call_dicts, root=root)
    tools_by_name = tool_node.tools_by_name
    collected: list[ToolMessage] = []
    batch_sizes = [len(b) for b in batches]

    for batch in batches:
        if len(batch) == 1 or _batch_needs_serial(batch, root=root):
            for d in batch:
                collected.append(_execute_tool_call(tools_by_name, d))
            continue
        # 纯只读批：线程池并行
        with ThreadPoolExecutor(max_workers=min(8, len(batch))) as pool:
            futs = [pool.submit(_execute_tool_call, tools_by_name, d) for d in batch]
            # 保持批内提交顺序
            for fut in futs:
                collected.append(fut.result())

    by_tid = {
        str(getattr(m, "tool_call_id", "") or ""): m
        for m in collected
        if getattr(m, "tool_call_id", None)
    }
    ordered: list[ToolMessage] = []
    for d in call_dicts:
        tid = str(d.get("id") or "")
        if tid and tid in by_tid:
            ordered.append(by_tid[tid])
        else:
            # 兜底：按名从剩余取
            for m in collected:
                if m not in ordered and str(m.name or "") == d["name"]:
                    ordered.append(m)
                    break

    return {"messages": ordered, "_tool_batch_sizes": batch_sizes}
