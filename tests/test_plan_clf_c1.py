"""PLAN-CLF C1：规则引擎对黄金集 clear_* 定案；ambiguous 须为低置信。"""

from __future__ import annotations

import json
from pathlib import Path

from app.classify import classify_plan_need_rules, need_plan

_GOLD = Path(__file__).resolve().parent / "fixtures" / "plan_clf_gold.jsonl"


def _load_gold() -> list[dict]:
    """读取 plan_clf 黄金 jsonl。"""
    rows: list[dict] = []
    for line in _GOLD.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def test_gold_clear_simple_high_and_skip_plan():
    """clear_simple：高置信且 need_plan=False。"""
    for row in _load_gold():
        if row["band"] != "clear_simple":
            continue
        v = classify_plan_need_rules(row["text"])
        assert v.need_plan is False, (row["id"], row["text"], v)
        assert v.confidence == "high", (row["id"], v)
        assert need_plan(row["text"]) is False


def test_gold_clear_complex_high_and_need_plan():
    """clear_complex：高置信且 need_plan=True。"""
    for row in _load_gold():
        if row["band"] != "clear_complex":
            continue
        v = classify_plan_need_rules(row["text"])
        assert v.need_plan is True, (row["id"], row["text"], v)
        assert v.confidence == "high", (row["id"], v)
        assert need_plan(row["text"]) is True


def test_gold_ambiguous_low_confidence():
    """ambiguous：规则不得假装高置信（交给后续 LLM）。"""
    for row in _load_gold():
        if row["band"] != "ambiguous":
            continue
        v = classify_plan_need_rules(row["text"])
        assert v.confidence == "low", (row["id"], row["text"], v)


def test_explain_refactor_not_plan():
    """含 refactor 的解释句应判简单。"""
    assert need_plan("解释一下什么是 refactor") is False


def test_verdict_to_dict_shape():
    """Verdict 可序列化。"""
    d = classify_plan_need_rules("请重构代码结构").to_dict()
    assert d["need_plan"] is True
    assert d["confidence"] == "high"
    assert d["source"] == "rules"
    assert isinstance(d["signals"], list)
