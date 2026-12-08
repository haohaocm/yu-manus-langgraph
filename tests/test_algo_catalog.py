"""离线校验 evals/algo 目录：参考解对全部用例通过。"""

from __future__ import annotations

import ast
import copy
from typing import Any

import pytest

from evals.algo.catalog import get_algo_catalog
from evals.algo.solutions import get_entry


def _normalize_three_sum(got: list[list[int]]) -> list[list[int]]:
    """三元组结果排序后比较。"""
    return sorted(sorted(t) for t in got)


def _normalize_anagram_groups(got: list[list[str]]) -> set[frozenset[str]]:
    """异位词分组忽略组序与组内序。"""
    return {frozenset(g) for g in got}


def _assert_expected(got: Any, expected: Any) -> None:
    """支持普通相等与 special: 标记。"""
    if isinstance(expected, str) and expected.startswith("special:anagram_groups"):
        # 期望由输入决定；本分支在调用方处理
        return
    if isinstance(expected, str) and expected.startswith("special:set_eq:"):
        want = ast.literal_eval(expected.split(":", 2)[2])
        assert set(got) == set(want)
        return
    if isinstance(expected, list) and expected and isinstance(expected[0], list):
        # three_sum 等：比较多重集合
        if all(isinstance(x, int) for row in expected for x in row):
            assert _normalize_three_sum(got) == _normalize_three_sum(expected)
            return
    assert got == expected


@pytest.mark.parametrize("case", get_algo_catalog(), ids=lambda c: c.id)
def test_algo_reference_solutions(case) -> None:
    """每道目录题：参考解跑完所有 cases。"""
    fn = get_entry(case.entry)
    for args, expected in case.cases:
        # 岛屿等题会改 grid，须深拷贝
        call_args = copy.deepcopy(args)
        got = fn(*call_args)
        if isinstance(expected, str) and expected.startswith("special:anagram_groups"):
            # 用输入 strs 构造期望分组（按排序字母键）
            strs = call_args[0]
            from collections import defaultdict

            buckets: dict[tuple, list[str]] = defaultdict(list)
            for w in strs:
                buckets[tuple(sorted(w))].append(w)
            want = _normalize_anagram_groups(list(buckets.values()))
            assert _normalize_anagram_groups(got) == want
        else:
            _assert_expected(got, expected)


def test_catalog_size_and_unique_ids() -> None:
    """目录应有一批题且 id 唯一。"""
    cats = get_algo_catalog()
    assert len(cats) >= 25
    ids = [c.id for c in cats]
    assert len(ids) == len(set(ids))
