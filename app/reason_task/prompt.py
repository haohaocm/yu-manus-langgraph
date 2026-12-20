"""
REASON-TASK T1：按任务类型拼 reason 用的 policy 文本。

主节点只调用本模块，便于单测与改文案。工具白名单见 ``app.reason_task.tools``（T2）。
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.reason_task.types import TaskType, normalize_task_type

_POLICY_BY_TYPE: dict[TaskType, str] = {
    TaskType.QA: (
        "[reason_policy] type=qa\n"
        "This turn is Q&A / explanation / greeting. "
        "Answer directly when you already have enough context. "
        "Do not write or edit workspace files unless the user explicitly asks. "
        "Prefer no tools, or read-only tools, over write_file / str_replace / run_shell. "
        "Call terminate when the answer is complete."
    ),
    TaskType.EDIT: (
        "[reason_policy] type=edit\n"
        "This turn is a coding / file-change task. "
        "Read or search relevant files before editing. "
        "Prefer str_replace for small edits and write_file for new files. "
        "After changes, run tests or a focused check when the user asked for verification. "
        "Call terminate when the requested change is done."
    ),
    TaskType.EXPLORE: (
        "[reason_policy] type=explore\n"
        "This turn is read-only exploration (list, grep, search, explain usage). "
        "Do not write or edit files unless the user later asks to change code. "
        "Use list_dir / read_file / grep / semantic_search / explore_codebase as needed. "
        "Call terminate after reporting findings."
    ),
    TaskType.GENERAL: (
        "[reason_policy] type=general\n"
        "Task type is unspecified. Follow the user goal with the available tools. "
        "Prefer the smallest action that moves the task forward. "
        "Call terminate when the goal is met or clearly blocked."
    ),
}


def build_reason_policy_prompt(
    task_type: str | TaskType | None,
    *,
    task_text: str = "",
    settings: Settings | None = None,
) -> str:
    """
    按任务类型构造注入 reason 的 policy 块。

    ``task_text`` 预留（T1 不写入正文，避免重复用户原话）。
    开关 ``REASON_TASK_POLICY_ENABLED=false`` 时返回空串。
    """
    s = settings or get_settings()
    if not bool(getattr(s, "reason_task_policy_enabled", True)):
        return ""
    kind = normalize_task_type(task_type)
    _ = (task_text or "").strip()
    return _POLICY_BY_TYPE.get(kind, _POLICY_BY_TYPE[TaskType.GENERAL])
