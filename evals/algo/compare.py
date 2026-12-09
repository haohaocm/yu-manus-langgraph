"""
算法题结果比较：统一 ordinary / 无序三元组 / 异位词分组 / set_eq。

供离线 pytest 与独立 judge 共用，避免 dogfood 只靠 Agent 自写 assert。
"""

from __future__ import annotations

import ast
from collections import defaultdict
from typing import Any


def normalize_three_sum(got: list[list[int]]) -> list[list[int]]:
    """三元组结果排序后比较。"""
    return sorted(sorted(t) for t in got)


def normalize_anagram_groups(got: list[list[str]]) -> set[frozenset[str]]:
    """异位词分组忽略组序与组内序。"""
    return {frozenset(g) for g in got}


def normalize_list_of_lists(got: list[list[Any]]) -> list[list[Any]]:
    """二维列表：行内排序后再按行排序（组合/排列类可按题选用）。"""
    return sorted(sorted(row) if all(isinstance(x, (int, str)) for x in row) else row for row in got)


def expected_anagram_groups_from_input(strs: list[str]) -> set[frozenset[str]]:
    """由输入构造异位词分组期望。"""
    buckets: dict[tuple, list[str]] = defaultdict(list)
    for w in strs:
        buckets[tuple(sorted(w))].append(w)
    return normalize_anagram_groups(list(buckets.values()))


def compare_result(got: Any, expected: Any, *, input_args: tuple[Any, ...] | None = None) -> None:
    """
    比较实际输出与期望；失败则 assert。

    支持：
    - special:anagram_groups（需 input_args[0] 为 strs）
    - special:set_eq:[...]
    - list[list[int]] 三数之和式规范化
    - list[list[...]] 且 expected 含 special:combos → 行多重集合比较
    - 普通 ==
    """
    if isinstance(expected, str) and expected.startswith("special:anagram_groups"):
        if not input_args:
            raise AssertionError("anagram_groups 比较需要 input_args")
        want = expected_anagram_groups_from_input(input_args[0])
        assert normalize_anagram_groups(got) == want
        return
    if isinstance(expected, str) and expected.startswith("special:set_eq:"):
        want = ast.literal_eval(expected.split(":", 2)[2])
        assert set(got) == set(want)
        return
    if isinstance(expected, str) and expected.startswith("special:perm_set:"):
        # 全排列：比较多重集合（每行已是排列）
        want = ast.literal_eval(expected.split(":", 2)[2])
        assert sorted(got) == sorted(want)
        return
    if isinstance(expected, str) and expected.startswith("special:combo_set:"):
        want = ast.literal_eval(expected.split(":", 2)[2])
        assert normalize_list_of_lists(got) == normalize_list_of_lists(want)
        return
    if isinstance(expected, str) and expected.startswith("special:longest_palindrome"):
        if not input_args:
            raise AssertionError("longest_palindrome 比较需要 input_args")
        s = input_args[0]
        assert isinstance(got, str)
        assert got == got[::-1], f"not palindrome: {got!r}"
        assert got in s or not got
        # 最长长度：中心扩展暴力（测例短）
        best = 0
        n = len(s)

        def expand(l: int, r: int) -> int:
            while l >= 0 and r < n and s[l] == s[r]:
                l -= 1
                r += 1
            return r - l - 1

        for i in range(n):
            best = max(best, expand(i, i), expand(i, i + 1))
        assert len(got) == best
        return
    if isinstance(expected, list) and expected and isinstance(expected[0], list):
        if all(isinstance(x, int) for row in expected for x in row):
            assert normalize_three_sum(got) == normalize_three_sum(expected)
            return
    assert got == expected
