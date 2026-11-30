"""PLAN-CLF 加厚题：挂在 hard100 之后。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.classify import classify_plan_need, classify_plan_need_rules
from evals.ca7.cases import EvalCase, EvalResult
from evals.ca7.hard100 import _ok
from tests.test_phase1_manus_graph import ScriptedChatModel


def get_hard_plan_clf_cases() -> list[EvalCase]:
    """3 道 PLAN-CLF 扩展题。"""

    def run_p01() -> EvalResult:
        v = classify_plan_need_rules("解释一下什么是 refactor")
        ok = (not v.need_plan) and v.confidence == "high"
        return _ok("PC01_qa_vs_keyword", "问答压过 refactor 词", ok, str(v.to_dict()))

    def run_p02() -> EvalResult:
        model = ScriptedChatModel(
            responses=[AIMessage(content='{"need_plan": true, "reason": "auth work"}')]
        )
        v = classify_plan_need(
            "帮我把登录弄好",
            model=model,
            mode="hybrid",
        )
        ok = v.need_plan and v.source == "llm"
        return _ok("PC02_hybrid_ambiguous_llm", "模糊带走 LLM", ok, str(v.to_dict()))

    def run_p03() -> EvalResult:
        model = ScriptedChatModel(
            responses=[AIMessage(content='{"need_plan": false, "reason": "x"}')]
        )
        v = classify_plan_need(
            "请重构代码结构",
            model=model,
            mode="hybrid",
        )
        ok = v.need_plan and v.source == "rules"
        return _ok("PC03_hybrid_clear_no_llm", "清晰复杂不调 LLM", ok, f"source={v.source}")

    return [
        EvalCase("PC01", "PLAN-CLF：问答 vs 关键词", "offline", "rules", run_p01),
        EvalCase("PC02", "PLAN-CLF：hybrid 模糊", "offline", "hybrid", run_p02),
        EvalCase("PC03", "PLAN-CLF：hybrid 清晰", "offline", "hybrid", run_p03),
    ]
