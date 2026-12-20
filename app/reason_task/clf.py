"""
REASON-TASK T0：任务类型规则分类（不调 LLM）。

优先级：空/过短 → general；寒暄 → qa；强改码 → edit；
「如何实现」等讲解 → qa；调研摸底 → explore；纯问答 → qa；否则 general。
"""

from __future__ import annotations

import re

from app.reason_task.types import TaskType, TaskTypeVerdict

_GREETING_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|谢谢|感谢|ok|okay|hi|hello|hey|thanks|thx)[\s!！。.?？]*$",
    re.IGNORECASE,
)

_QA_RE = re.compile(
    "|".join(
        [
            r"什么是",
            r"啥是",
            r"解释一下",
            r"请解释",
            r"有何区别",
            r"有什么区别",
            r"区别是什么",
            r"简述",
            r"翻译成",
            r"翻译为",
            r"\bwhat\s+is\b",
            r"\bplease\s+explain\b",
            r"\bexplain\b",
            r"\bdifference\s+between\b",
        ]
    ),
    re.IGNORECASE,
)

_HOWTO_IMPL_RE = re.compile(r"(如何|怎么|怎样)(去)?实现", re.IGNORECASE)

_EDIT_RE = re.compile(
    "|".join(
        [
            r"重构",
            r"修复",
            r"改代码",
            r"修改代码",
            r"写文件",
            r"写入文件",
            r"创建文件",
            r"添加功能",
            r"写一个",
            r"写测试",
            r"请实现",
            r"帮我实现",
            r"去实现",
            r"write_file",
            r"str_replace",
            r"\bimplement\b",
            r"\brefactor\b",
            r"\bfix\b",
        ]
    ),
    re.IGNORECASE,
)

_EXPLORE_RE = re.compile(
    "|".join(
        [
            r"看看目录",
            r"列出目录",
            r"有哪些文件",
            r"摸底",
            r"找出",
            r"搜索",
            r"检索",
            r"用法",
            r"在哪些地方",
            r"list_dir",
            r"semantic_search",
            r"\bexplore\b",
            r"\bgrep\b",
        ]
    ),
    re.IGNORECASE,
)


def classify_task_type(user_message: str) -> TaskTypeVerdict:
    """
    用规则判定任务类型。

    分类失败或无强信号时回落 ``general``。
    """
    text = (user_message or "").strip()
    signals: list[str] = []

    if not text or len(text) < 2:
        return TaskTypeVerdict(
            TaskType.GENERAL,
            reason="too_short_or_empty",
            signals=("len_gate",),
        )

    if _GREETING_RE.match(text):
        return TaskTypeVerdict(
            TaskType.QA,
            reason="greeting_or_ack",
            signals=("greeting",),
        )

    edit_hit = bool(_EDIT_RE.search(text))
    howto_hit = bool(_HOWTO_IMPL_RE.search(text))
    qa_hit = bool(_QA_RE.search(text))
    explore_hit = bool(_EXPLORE_RE.search(text))

    if edit_hit:
        signals.append("edit_strong")
    if howto_hit:
        signals.append("howto_implement")
    if qa_hit:
        signals.append("qa_or_explain")
    if explore_hit:
        signals.append("explore")

    # 讲解「如何实现」且没有强落地词 → 问答
    if howto_hit and not edit_hit:
        return TaskTypeVerdict(
            TaskType.QA,
            reason="howto_explain",
            signals=tuple(signals),
        )

    # 问答句里偶然带 implement 词：仍当 qa
    if qa_hit and not edit_hit:
        return TaskTypeVerdict(
            TaskType.QA,
            reason="qa_or_explain",
            signals=tuple(signals),
        )

    if edit_hit:
        return TaskTypeVerdict(
            TaskType.EDIT,
            reason="edit_signals",
            signals=tuple(signals),
        )

    if explore_hit:
        return TaskTypeVerdict(
            TaskType.EXPLORE,
            reason="explore_signals",
            signals=tuple(signals),
        )

    if qa_hit:
        return TaskTypeVerdict(
            TaskType.QA,
            reason="qa_or_explain",
            signals=tuple(signals),
        )

    return TaskTypeVerdict(
        TaskType.GENERAL,
        reason="no_strong_signal_default_general",
        signals=tuple(signals) or ("none",),
    )
