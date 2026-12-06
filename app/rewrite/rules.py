"""
QUERY-REWRITE：规则门控（不调 LLM）。

流程：先归一化 → 高置信规则定案（skip / 规则澄清）→ 否则低置信交 LLM。
"""

from __future__ import annotations

import re

from app.rewrite.normalize import normalize_query
from app.rewrite.result import RewriteResult

# 用户拍板：归一化后字符数 < 10 → skip
_MIN_REWRITE_CHARS = 10

# 纯寒暄 / 感谢（整句匹配）
_GREETING_RE = re.compile(
    r"^(?:"
    r"你好|您好|嗨|哈喽|早|早上好|晚上好|"
    r"谢谢|感谢|再见|拜拜|"
    r"hi|hello|hey|thanks|thank\s*you|thx|bye|good\s*morning|good\s*evening"
    r")[\s!!.?？]*$",
    re.IGNORECASE,
)

# 纯确认 / 继续（整句）
_ACK_RE = re.compile(
    r"^(?:"
    r"好|好的|行|行的|可以|没问题|收到|了解|明白|继续|接着做|往下|"
    r"ok|okay|yes|yep|yeah|sure|continue|go\s*on|got\s*it"
    r")[\s!!.?？]*$",
    re.IGNORECASE,
)

# 纯取消 / 停止意向（整句）——仍 skip 改写，交给后续会话处理
_CANCEL_RE = re.compile(
    r"^(?:"
    r"停|停止|取消|算了|不用了|先这样|"
    r"stop|cancel|never\s*mind|nvm"
    r")[\s!!.?？]*$",
    re.IGNORECASE,
)

# 高置信：缺关键对象的破坏性短指令 → 规则澄清（不调 LLM）
_DESTRUCTIVE_VAGUE_RE = re.compile(
    r"(删除|删掉|删了|移除|清空|drop\s+table|rm\s+-rf|format)",
    re.IGNORECASE,
)
_HAS_PATH_OR_NAME_RE = re.compile(
    r"("
    r"[A-Za-z]:\\|/[\w./\-]+|"  # 路径味道
    r"[\w.\-]+\.(py|md|txt|json|yml|yaml|java|ts|tsx|js|go)|"  # 文件名
    r"`[^`]+`|"  # 反引号标识
    r"表\s*\w+|table\s+\w+"
    r")",
    re.IGNORECASE,
)

# 高置信：仅「看看/是什么」且无具体对象 → skip（寒暄级）已由短句覆盖；
# 若归一化后仍模糊的「那个/这个」破坏类上面已处理。


def _high_skip(text: str, *, reason: str, signals: tuple[str, ...]) -> RewriteResult:
    """构造高置信 skip 结果。"""
    return RewriteResult(
        rewritten_text=text,
        need_clarify=False,
        clarify_question=None,
        confidence="high",
        source="skip",
        reason=reason,
        signals=signals,
    )


def rewrite_query_rules(user_message: str) -> RewriteResult:
    """
    归一化后用规则定案：寒暄/确认/短句 skip；模糊删除等规则澄清；否则低置信。

    低置信时 ``rewritten_text`` 为归一化文本，由 hybrid 决定是否调用 LLM。
    """
    normalized = normalize_query(user_message)
    n = len(normalized)

    if not normalized:
        return _high_skip("", reason="empty_after_normalize", signals=("empty",))

    if _GREETING_RE.match(normalized):
        return _high_skip(
            normalized,
            reason="greeting_skip",
            signals=("greeting", f"len={n}"),
        )

    if _ACK_RE.match(normalized):
        return _high_skip(
            normalized,
            reason="ack_skip",
            signals=("ack", f"len={n}"),
        )

    if _CANCEL_RE.match(normalized):
        return _high_skip(
            normalized,
            reason="cancel_skip",
            signals=("cancel", f"len={n}"),
        )

    # 破坏性 + 无路径/文件名 → 规则澄清（优先于短句 skip，避免「删了」被 len 吃掉）
    if _DESTRUCTIVE_VAGUE_RE.search(normalized) and not _HAS_PATH_OR_NAME_RE.search(
        normalized
    ):
        return RewriteResult(
            rewritten_text=normalized,
            need_clarify=True,
            clarify_question="请给出要操作的具体路径或文件/表名。",
            confidence="high",
            source="rules",
            reason="destructive_vague_clarify",
            signals=("destructive_vague", f"len={n}"),
        )

    if n < _MIN_REWRITE_CHARS:
        return _high_skip(
            normalized,
            reason=f"len<{_MIN_REWRITE_CHARS}_skip",
            signals=("short_skip", f"len={n}"),
        )

    return RewriteResult(
        rewritten_text=normalized,
        need_clarify=False,
        clarify_question=None,
        confidence="low",
        source="rules",
        reason="rules_ambiguous_need_llm",
        signals=("need_llm", f"len={n}"),
    )
