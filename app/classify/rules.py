"""
PLAN-CLF C1：分层规则分类（不调 LLM）。

打分思路：简单信号与复杂信号分别累加；差距大→高置信；接近或冲突→低置信（模糊带）。
"""

from __future__ import annotations

import re

from app.classify.verdict import PlanNeedVerdict

# ---------------------------------------------------------------------------
# 简单倾向（问答 / 寒暄 / 心算）
# ---------------------------------------------------------------------------

_GREETING_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|谢谢|感谢|ok|okay|hi|hello|hey|thanks|thx)[\s!！。.?？]*$",
    re.IGNORECASE,
)

_QA_RE = re.compile(
    "|".join(
        [
            r"什么是",
            r"啥是",
            r"只问概念",
            r"解释一下",
            r"请解释",
            r"有何区别",
            r"有什么区别",
            r"区别是什么",
            r"简述",
            r"翻译成",
            r"翻译为",
            r"通不通顺",
            r"现在几点",
            r"今天天气",
            r"\bwhat\s+is\b",
            r"\bplease\s+explain\b",
            r"\bexplain\s+what\b",
            r"\bdifference\s+between\b",
        ]
    ),
    re.IGNORECASE,
)

_ARITH_RE = re.compile(
    r"^[\d\s+\-*/×÷?=what\s+is]+$",
    re.IGNORECASE,
)

# 「如何实现/怎么实现」偏讲解，除非同时有强落地词
_HOWTO_IMPL_RE = re.compile(r"(如何|怎么|怎样)(去)?实现", re.IGNORECASE)

# ---------------------------------------------------------------------------
# 复杂倾向（改工程 / 工具名 / 多步落地）
# ---------------------------------------------------------------------------

_COMPLEX_STRONG_RE = re.compile(
    "|".join(
        [
            r"重构",
            r"修复",
            r"多文件",
            r"编写",
            r"改代码",
            r"修改代码",
            r"创建文件",
            r"写入文件",
            r"添加功能",
            r"写一个",
            r"写测试",
            r"联动改造",
            r"迁到",
            r"迁移",
            r"apply[_\s-]?patch",
            r"write_file",
            r"str_replace",
            r"run_shell",
            r"\bimplement\b",
            r"\brefactor\b",
            r"\bfix\b",
            # 「请实现 / 帮我实现」强落地；单独「实现」较弱，放 soft
            r"请实现",
            r"帮我实现",
            r"去实现",
        ]
    ),
    re.IGNORECASE,
)

_COMPLEX_SOFT_RE = re.compile(
    "|".join(
        [
            r"实现",
            r"改造",
            r"优化一下",
            r"弄好",
            r"弄一下",
            r"处理一下",
            r"帮我把",
            r"加上",
            r"改进",
            r"整理一下",
            r"\bhelp\s+with\b",
            r"\bmake\s+it\s+better\b",
        ]
    ),
    re.IGNORECASE,
)

# 审阅/问诊偏不强制 plan（模糊时 lean false）
_REVIEWISH_RE = re.compile(
    "|".join(
        [
            r"有没有问题",
            r"是怎么回事",
            r"帮我看看",
            r"检查依赖",
            r"有没有漏洞",
        ]
    ),
    re.IGNORECASE,
)


def classify_plan_need_rules(user_message: str) -> PlanNeedVerdict:
    """
    用分层规则判断是否需要显式 plan。

    返回带 confidence 的 Verdict：high 可供 hybrid 直接定案；low 表示模糊带。
    """
    text = (user_message or "").strip()
    signals: list[str] = []

    if not text or len(text) < 4:
        return PlanNeedVerdict(
            need_plan=False,
            confidence="high",
            reason="too_short_or_empty",
            signals=("len_gate",),
        )

    if _GREETING_RE.match(text):
        return PlanNeedVerdict(
            need_plan=False,
            confidence="high",
            reason="greeting_or_ack",
            signals=("greeting",),
        )

    if _ARITH_RE.match(text) and any(c.isdigit() for c in text):
        return PlanNeedVerdict(
            need_plan=False,
            confidence="high",
            reason="arithmetic_or_trivial",
            signals=("arith",),
        )

    simple_score = 0
    complex_score = 0

    if _QA_RE.search(text):
        simple_score += 4
        signals.append("qa_or_explain")

    if _HOWTO_IMPL_RE.search(text):
        simple_score += 2
        signals.append("howto_implement")

    if _REVIEWISH_RE.search(text):
        simple_score += 2
        signals.append("reviewish")

    if _COMPLEX_STRONG_RE.search(text):
        complex_score += 4
        signals.append("complex_strong")

    if _COMPLEX_SOFT_RE.search(text):
        complex_score += 2
        signals.append("complex_soft")

    # 问答压过「句子里偶然出现的 implement/refactor 词」
    if "qa_or_explain" in signals and complex_score > 0:
        complex_score = max(0, complex_score - 3)
        signals.append("qa_dominates_keyword")

    # 如何实现 + 无强落地 → 偏讲解
    if "howto_implement" in signals and "complex_strong" not in signals:
        complex_score = max(0, complex_score - 2)

    if complex_score == 0 and simple_score == 0:
        # 无改码/问答信号：默认当简单任务，高置信跳过 plan（也避免 hybrid 无谓调 LLM）
        return PlanNeedVerdict(
            need_plan=False,
            confidence="high",
            reason="no_strong_signal_default_simple",
            signals=tuple(signals) or ("none",),
        )

    delta = complex_score - simple_score

    # 高置信：一侧足够强且明显领先（弱信号如「看看/弄一下」不单独定案）
    if delta >= 3 and complex_score >= 4:
        return PlanNeedVerdict(
            need_plan=True,
            confidence="high",
            reason="clear_complex_signals",
            signals=tuple(signals),
        )
    if delta <= -2 and simple_score >= 4:
        return PlanNeedVerdict(
            need_plan=False,
            confidence="high",
            reason="clear_simple_signals",
            signals=tuple(signals),
        )

    # 模糊带：略偏复杂则 need=True，否则 False（交给 hybrid 的 LLM）
    lean_plan = delta > 0
    return PlanNeedVerdict(
        need_plan=lean_plan,
        confidence="low",
        reason="ambiguous_band",
        signals=tuple(signals),
    )
