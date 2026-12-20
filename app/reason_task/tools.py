"""
REASON-TASK T2：按任务类型收紧工具白名单。

规则是预写对照表（不是每次再让模型选工具集）。
HITL / 路径沙箱仍优先：白名单只决定「这类任务默认可点名哪些工具」。
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings, get_settings
from app.reason_task.types import TaskType, normalize_task_type

# 只读 + 结束；qa / explore 默认用这一档
_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "terminate",
        "workspace_info",
        "list_dir",
        "read_file",
        "grep",
        "semantic_search",
        "explore_codebase",
        "mcp_list_tools",
        "mcp_tool_schema",
        "add",
        "echo",
    }
)

# 改仓 / 执行 / MCP 调用；仅 edit / general 默认开放
_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "str_replace",
        "run_shell",
        "mcp_call",
        "mcp_call_many",
    }
)

# None = 不收紧（全量，仍受 HITL）
_ALLOW_BY_TYPE: dict[TaskType, frozenset[str] | None] = {
    TaskType.QA: _READ_ONLY_TOOLS,
    TaskType.EXPLORE: _READ_ONLY_TOOLS,
    TaskType.EDIT: None,
    TaskType.GENERAL: None,
}


def allowed_tool_names_for_type(
    task_type: str | TaskType | None,
) -> frozenset[str] | None:
    """
    返回该类型允许的工具名集合。

    ``None`` 表示不收紧（edit / general）。
    """
    kind = normalize_task_type(task_type)
    return _ALLOW_BY_TYPE.get(kind, None)


def is_tool_allowed(
    tool_name: str,
    task_type: str | TaskType | None,
    *,
    settings: Settings | None = None,
) -> bool:
    """判断工具名是否允许；开关关闭时一律 True。"""
    s = settings or get_settings()
    if not bool(getattr(s, "reason_task_tool_filter_enabled", True)):
        return True
    allow = allowed_tool_names_for_type(task_type)
    if allow is None:
        return True
    name = str(tool_name or "").strip()
    return name in allow


def filter_tools_for_task_type(
    tools: list,
    task_type: str | TaskType | None,
    *,
    settings: Settings | None = None,
) -> list:
    """
    按类型过滤 bind_tools 用的工具列表。

    开关关闭或该类型不收紧时原样返回。``terminate`` 始终保留。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "reason_task_tool_filter_enabled", True)):
        return list(tools)
    allow = allowed_tool_names_for_type(task_type)
    if allow is None:
        return list(tools)
    out: list = []
    for t in tools:
        name = str(getattr(t, "name", "") or "").strip()
        if name == "terminate" or name in allow:
            out.append(t)
    return out


def _tool_call_name(call: object) -> str:
    """从 dict 或对象形式的 tool_call 取出工具名。"""
    if isinstance(call, dict):
        return str(call.get("name") or "").strip()
    return str(getattr(call, "name", "") or "").strip()


def _tool_call_id(call: object) -> str:
    """从 dict 或对象形式的 tool_call 取出 id，供拦截 ToolMessage 对齐。"""
    if isinstance(call, dict):
        return str(call.get("id") or call.get("tool_call_id") or "").strip()
    return str(getattr(call, "id", "") or "").strip()


def block_disallowed_tool_calls(
    state: dict,
    *,
    settings: Settings | None = None,
) -> tuple[dict, list[ToolMessage], list[str]]:
    """
    把末条 AIMessage 里不被当前 task_type 允许的 tool_calls 摘掉。

    返回 ``(供 ToolNode 执行的 state 副本, 拦截产生的 ToolMessage, 被拦工具名)``。
    无拦截时 state 原样、后两项为空。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "reason_task_tool_filter_enabled", True)):
        return state, [], []

    messages = list(state.get("messages") or [])
    if not messages:
        return state, [], []

    last = messages[-1]
    if not isinstance(last, AIMessage):
        return state, [], []

    calls = list(getattr(last, "tool_calls", None) or [])
    if not calls:
        return state, [], []

    task_type = state.get("task_type")
    kept: list = []
    blocked_msgs: list[ToolMessage] = []
    blocked_names: list[str] = []
    for call in calls:
        name = _tool_call_name(call)
        if is_tool_allowed(name, task_type, settings=s):
            kept.append(call)
            continue
        blocked_names.append(name or "unknown")
        tid = _tool_call_id(call) or "blocked"
        blocked_msgs.append(
            ToolMessage(
                content=(
                    f"error: tool '{name}' is not allowed for "
                    f"task_type={normalize_task_type(task_type).value}"
                ),
                name=name or "unknown",
                tool_call_id=tid,
            )
        )

    if not blocked_msgs:
        return state, [], []

    new_ai = last.model_copy(update={"tool_calls": kept})
    new_state = dict(state)
    new_state["messages"] = [*messages[:-1], new_ai]
    return new_state, blocked_msgs, blocked_names
