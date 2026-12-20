"""DIFF-CLF T0～T1：规则难度分类器单测与 12 题一致率防回退断言（离线）。"""

from __future__ import annotations

import re

import pytest

from app.routing.difficulty import (
    RULES,
    classify_difficulty,
    count_mentioned_files,
    count_numbered_items,
)
from evals.eng.diff_clf_eval import evaluate_difficulty_clf


def test_empty_and_unmatched_default_to_mid() -> None:
    """空题面或未命中任何规则时，兜底判 mid（source='default'）。"""
    v_empty = classify_difficulty("   ")
    assert (v_empty.tier, v_empty.score, v_empty.source) == ("mid", 0, "default")

    v_unknown = classify_difficulty("帮我看看这个东西")
    assert (v_unknown.tier, v_unknown.score, v_unknown.source) == ("mid", 0, "default")


@pytest.mark.parametrize(
    "prompt",
    [
        "这个常量定义在哪个文件？请只读代码回答",
        "解释一下这个模块是什么意思，不要修改任何文件",
        "说明用途即可，不要改代码",
    ],
)
def test_readonly_routes_directly_to_low(prompt: str) -> None:
    """只读问答直接判 low，不走加分。"""
    v = classify_difficulty(prompt)
    assert (v.tier, v.score, v.source) == ("low", 0, "rules")
    assert any("只读" in r for r in v.reasons)


def test_count_mentioned_files_dedup_and_scoring() -> None:
    """文件名提取去重：1 个不加分，2 个 +1，3 个及以上 +2。"""
    assert count_mentioned_files("改 a.py 和 A.PY") == ["a.py"]
    assert count_mentioned_files("改 a.py、b.json 和 c.md") == ["a.py", "b.json", "c.md"]

    v2 = classify_difficulty("修改 a.py 和 b.py")
    assert v2.score == 1 and v2.tier == "low"
    assert "文件数=2(+1)" in v2.reasons

    v3 = classify_difficulty("修改 a.py、b.py 和 c.json")
    assert v3.score == 2 and v3.tier == "mid"
    assert "文件数=3(+2)" in v3.reasons


def test_count_numbered_and_bulleted_items() -> None:
    """编号列表与无序列表均能统计需求条数；≥3 条加 1 分。"""
    assert count_numbered_items("1. 甲 2. 乙 3. 丙") == 3
    assert count_numbered_items("- 甲\n- 乙\n- 丙") == 3
    assert count_numbered_items("1. 甲 2. 乙") == 2

    v = classify_difficulty("请处理：\n- 第一条\n- 第二条\n- 第三条")
    assert v.score == 1 and "需求条数=3(+1)" in v.reasons


@pytest.mark.parametrize(
    ("rule_name", "hit_text", "miss_text"),
    [
        ("新增/实现", "请新增一个导出函数", "请修复这里的问题"),
        ("跨文件/重命名/重构", "把 foo 重命名为 bar 并同步更新", "把 foo 的注释改一下"),
        ("结构性问题", "修复包内的循环导入报错", "修复拼写错误"),
        ("整体实现", "按 docstring 写完这个类的全部方法", "补一个辅助函数"),
        ("质量要求高", "写测试且至少覆盖五种情况", "跑一下已有测试"),
    ],
)
def test_each_rule_hit_and_miss(rule_name: str, hit_text: str, miss_text: str) -> None:
    """RULES 中每条规则单独命中与不命中行为均符合预期。"""
    rule = next(r for r in RULES if r.name == rule_name)
    v_hit = classify_difficulty(hit_text)
    assert any(r.startswith(rule_name) for r in v_hit.reasons)
    assert v_hit.score >= rule.score

    v_miss = classify_difficulty(miss_text)
    assert not any(r.startswith(rule_name) for r in v_miss.reasons)


def test_reasons_sum_equals_score() -> None:
    """理由列表里每项括号中的分值之和必须等于 verdict.score。"""
    v = classify_difficulty(
        "请在 a.py、b.py 和 c.py 里新增折扣功能：1. 改模型；2. 改服务；3. 补测试且至少覆盖边界条件。"
    )
    parts = [int(m) for r in v.reasons for m in re.findall(r"\(\+(\d+)\)", r)]
    assert sum(parts) == v.score
    assert v.tier == "high"


def test_eval_eng_12_tasks_consistency_guard() -> None:
    """T1 防回退断言：12 道评测题一致率 ≥ 10/12，且判低不超过 1 题。"""
    res = evaluate_difficulty_clf()
    assert res["total"] == 12
    assert res["matched"] >= 10
    assert res["under"] <= 1
