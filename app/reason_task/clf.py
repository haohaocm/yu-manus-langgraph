"""
REASON-TASK T0 + GATE-TRIGGER T0：任务类型规则分类（不调 LLM），每个结论带置信度。

优先级：空/过短 → general；寒暄 → qa；只读声明 → explore/qa；
强改码与讲解冲突 → edit（低置信）；强改码 → edit；「如何实现」等讲解 → qa；
纯问答 → qa（带一般改码动作词时低置信）；一般改码动作词 → edit（低置信，优先于 explore）；
调研摸底 → explore；否则 general（低置信）。

低置信结论在混合模式（``TASK_CLF_MODE=hybrid``）下交给本地小模型复判，见 ``llm_clf``。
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

# 一般改码动作词：常见但也可能出现在讲解句里，命中只给低置信 edit
_EDIT_WEAK_RE = re.compile(
    "|".join(
        [
            r"新增",
            r"增加",
            r"添加",
            r"重命名",
            r"改名",
            r"新建",
            r"删除",
            r"移除",
            r"补充",
            r"补全",
            r"补一段",
            r"更新",
            r"替换",
            r"改为",
            r"改成",
            r"修改",
            r"实现",
            r"方法体",
            r"\brename\b",
        ]
    ),
    re.IGNORECASE,
)

# 只读声明：整句明确不让改仓；「不要修改方法签名」这类局部约束不算
_READONLY_RE = re.compile(
    "|".join(
        [
            r"只读",
            r"不(要|用|需要?)(修改|改动|写入?)任何",
            r"不(修改|改动|写入?)任何",
            r"无需(修改|改动)",
            r"不要(修改|改动)(代码|文件)",
            r"\bread[- ]only\b",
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
    用规则判定任务类型，并给出置信度（``high`` 可直接定案，``low`` 交混合模式复判）。

    无强信号时回落 ``general``（低置信）。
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
    weak_hit = bool(_EDIT_WEAK_RE.search(text))
    readonly_hit = bool(_READONLY_RE.search(text))
    howto_hit = bool(_HOWTO_IMPL_RE.search(text))
    qa_hit = bool(_QA_RE.search(text))
    explore_hit = bool(_EXPLORE_RE.search(text))

    if edit_hit:
        signals.append("edit_strong")
    if weak_hit:
        signals.append("edit_weak")
    if readonly_hit:
        signals.append("readonly")
    if howto_hit:
        signals.append("howto_implement")
    if qa_hit:
        signals.append("qa_or_explain")
    if explore_hit:
        signals.append("explore")
    sig = tuple(signals)

    # 明确只读声明：讲解句 → qa，否则按只读探索（可用读工具查代码）
    if readonly_hit:
        kind = TaskType.QA if qa_hit else TaskType.EXPLORE
        return TaskTypeVerdict(kind, reason="readonly_declared", signals=sig)

    # 强改码词与讲解词同时出现（如「解释一下如何修复」）：倾向 edit，但交给模型复判
    if edit_hit and (qa_hit or howto_hit):
        return TaskTypeVerdict(
            TaskType.EDIT, reason="edit_vs_explain_conflict", signals=sig, confidence="low"
        )

    if edit_hit:
        return TaskTypeVerdict(TaskType.EDIT, reason="edit_signals", signals=sig)

    # 讲解「如何实现」且没有强落地词 → 问答
    if howto_hit:
        return TaskTypeVerdict(TaskType.QA, reason="howto_explain", signals=sig)

    # 问答句：带一般改码动作词（如「解释一下新增的函数」）时低置信
    if qa_hit:
        return TaskTypeVerdict(
            TaskType.QA,
            reason="qa_or_explain",
            signals=sig,
            confidence="low" if weak_hit else "high",
        )

    # 一般改码动作词：倾向 edit（优先于 explore，避免「补一段用法说明」被带偏），低置信
    if weak_hit:
        return TaskTypeVerdict(
            TaskType.EDIT, reason="edit_weak_signals", signals=sig, confidence="low"
        )

    if explore_hit:
        return TaskTypeVerdict(TaskType.EXPLORE, reason="explore_signals", signals=sig)

    return TaskTypeVerdict(
        TaskType.GENERAL,
        reason="no_strong_signal_default_general",
        signals=sig or ("none",),
        confidence="low",
    )
