"""
算法题评测目录（DOGFOOD / EVAL-CODE 用）。

题名与题型参考公开面试清单（Blind 75 / Grind 75 / NeetCode 等常见主题），
题面与用例均为本仓库自写，不复制第三方题库原文。

每题：
- id / title / difficulty / tags / prompt（给 Agent 的中文任务说明）
- entry：参考解函数名（本包 solutions）
- cases：[(args_tuple_or_kwargs, expected), ...]；args 为位置参数元组
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AlgoCase:
    """单道算法评测题元数据。"""

    id: str
    title: str
    difficulty: str  # easy | medium | hard
    tags: tuple[str, ...]
    prompt: str
    entry: str
    cases: tuple[tuple[tuple[Any, ...], Any], ...]


def get_algo_catalog() -> list[AlgoCase]:
    """返回全部已挂参考解与用例的算法题。"""
    return list(_CATALOG)


# ---------------------------------------------------------------------------
# 目录（持续可加；先覆盖数组/哈希/双指针/栈/链表/树/DP/图 等常见模式）
# ---------------------------------------------------------------------------

_CATALOG: list[AlgoCase] = [
    AlgoCase(
        id="two_sum",
        title="两数之和",
        difficulty="easy",
        tags=("array", "hash"),
        prompt="写函数 two_sum(nums, target)->list[int]：返回两数下标，恰好一解。",
        entry="two_sum",
        cases=(
            (([2, 7, 11, 15], 9), [0, 1]),
            (([3, 2, 4], 6), [1, 2]),
            (([3, 3], 6), [0, 1]),
        ),
    ),
    AlgoCase(
        id="contains_duplicate",
        title="存在重复",
        difficulty="easy",
        tags=("array", "hash"),
        prompt="contains_duplicate(nums)->bool：是否有任意值出现两次。",
        entry="contains_duplicate",
        cases=(
            (([1, 2, 3, 1],), True),
            (([1, 2, 3, 4],), False),
            (([1, 1, 1, 3, 3, 4, 3, 2, 4, 2],), True),
        ),
    ),
    AlgoCase(
        id="valid_anagram",
        title="有效字母异位词",
        difficulty="easy",
        tags=("string", "hash"),
        prompt="valid_anagram(s, t)->bool：t 是否 s 的字母异位词（小写）。",
        entry="valid_anagram",
        cases=(
            (("anagram", "nagaram"), True),
            (("rat", "car"), False),
            (("a", "ab"), False),
        ),
    ),
    AlgoCase(
        id="valid_parentheses",
        title="有效括号",
        difficulty="easy",
        tags=("stack", "string"),
        prompt="valid_parentheses(s)->bool：仅含 ()[]{} 时是否合法匹配。",
        entry="valid_parentheses",
        cases=(
            (("()",), True),
            (("()[]{}",), True),
            (("(]",), False),
            (("([)]",), False),
            (("{[]}",), True),
        ),
    ),
    AlgoCase(
        id="max_profit",
        title="买卖股票最佳时机",
        difficulty="easy",
        tags=("array", "greedy"),
        prompt="max_profit(prices)->int：至多一笔买卖的最大利润；不能则 0。",
        entry="max_profit",
        cases=(
            (([7, 1, 5, 3, 6, 4],), 5),
            (([7, 6, 4, 3, 1],), 0),
            (([2, 4, 1],), 2),
        ),
    ),
    AlgoCase(
        id="max_subarray",
        title="最大子数组和",
        difficulty="easy",
        tags=("array", "dp"),
        prompt="max_subarray(nums)->int：连续子数组最大和（Kadane）。",
        entry="max_subarray",
        cases=(
            (([-2, 1, -3, 4, -1, 2, 1, -5, 4],), 6),
            (([1],), 1),
            (([5, 4, -1, 7, 8],), 23),
        ),
    ),
    AlgoCase(
        id="climbing_stairs",
        title="爬楼梯",
        difficulty="easy",
        tags=("dp",),
        prompt="climbing_stairs(n)->int：每次 1 或 2 阶，到 n 阶的方法数。",
        entry="climbing_stairs",
        cases=(((2,), 2), ((3,), 3), ((5,), 8), ((1,), 1)),
    ),
    AlgoCase(
        id="binary_search",
        title="二分查找",
        difficulty="easy",
        tags=("array", "binary_search"),
        prompt="binary_search(nums, target)->int：升序数组中找 target 下标，没有则 -1。",
        entry="binary_search",
        cases=(
            (([-1, 0, 3, 5, 9, 12], 9), 4),
            (([-1, 0, 3, 5, 9, 12], 2), -1),
            (([5], 5), 0),
        ),
    ),
    AlgoCase(
        id="reverse_string",
        title="反转字符串",
        difficulty="easy",
        tags=("string", "two_pointers"),
        prompt="reverse_string(s)->list[str]：原地风格，返回反转后的字符列表。",
        entry="reverse_string",
        cases=(
            ((["h", "e", "l", "l", "o"],), ["o", "l", "l", "e", "h"]),
            ((["H", "a"],), ["a", "H"]),
        ),
    ),
    AlgoCase(
        id="valid_palindrome",
        title="验证回文串",
        difficulty="easy",
        tags=("string", "two_pointers"),
        prompt="valid_palindrome(s)->bool：只看字母数字，忽略大小写，是否回文。",
        entry="valid_palindrome",
        cases=(
            (("A man, a plan, a canal: Panama",), True),
            (("race a car",), False),
            ((" ",), True),
        ),
    ),
    AlgoCase(
        id="merge_sorted_lists_values",
        title="合并两升序链表（值列表版）",
        difficulty="easy",
        tags=("linked_list",),
        prompt="merge_sorted(a, b)->list：两升序 int 列表合并为一升序列表。",
        entry="merge_sorted",
        cases=(
            (([1, 2, 4], [1, 3, 4]), [1, 1, 2, 3, 4, 4]),
            (([], [0]), [0]),
            (([], []), []),
        ),
    ),
    AlgoCase(
        id="invert_tree_levels",
        title="翻转二叉树（层序值）",
        difficulty="easy",
        tags=("tree",),
        prompt=(
            "invert_tree_levels(levels)->list[list[int|None]]："
            "层序含 None 占位的二叉树翻转后的层序（同长度占位约定见 solutions）。"
        ),
        entry="invert_tree_levels",
        cases=(
            (([4, 2, 7, 1, 3, 6, 9],), [4, 7, 2, 9, 6, 3, 1]),
            (([2, 1, 3],), [2, 3, 1]),
            (([],), []),
        ),
    ),
    AlgoCase(
        id="max_depth_levels",
        title="二叉树最大深度（层序）",
        difficulty="easy",
        tags=("tree",),
        prompt="max_depth_levels(levels)->int：层序（无尾部无用 None）表示的树深度。",
        entry="max_depth_levels",
        cases=(
            (([3, 9, 20, None, None, 15, 7],), 3),
            (([1, None, 2],), 2),
            (([],), 0),
        ),
    ),
    AlgoCase(
        id="product_except_self",
        title="除自身以外数组的乘积",
        difficulty="medium",
        tags=("array", "prefix"),
        prompt="product_except_self(nums)->list[int]：output[i] 为除 nums[i] 外乘积；O(n) 且勿用除法。",
        entry="product_except_self",
        cases=(
            (([1, 2, 3, 4],), [24, 12, 8, 6]),
            (([-1, 1, 0, -3, 3],), [0, 0, 9, 0, 0]),
        ),
    ),
    AlgoCase(
        id="three_sum",
        title="三数之和",
        difficulty="medium",
        tags=("array", "two_pointers"),
        prompt="three_sum(nums)->list[list[int]]：和为 0 的不重复三元组，三元组内升序。",
        entry="three_sum",
        cases=(
            (([-1, 0, 1, 2, -1, -4],), [[-1, -1, 2], [-1, 0, 1]]),
            (([0, 1, 1],), []),
            (([0, 0, 0],), [[0, 0, 0]]),
        ),
    ),
    AlgoCase(
        id="longest_unique_substring",
        title="无重复字符的最长子串",
        difficulty="medium",
        tags=("string", "sliding_window"),
        prompt="length_of_longest_substring(s)->int：无重复字符最长子串长度。",
        entry="length_of_longest_substring",
        cases=(
            (("abcabcbb",), 3),
            (("bbbbb",), 1),
            (("pwwkew",), 3),
            (("",), 0),
        ),
    ),
    AlgoCase(
        id="group_anagrams",
        title="字母异位词分组",
        difficulty="medium",
        tags=("hash", "string"),
        prompt="group_anagrams(strs)->list[list[str]]：按异位词分组；组内顺序不限，组间不限。",
        entry="group_anagrams",
        cases=(
            ((["eat", "tea", "tan", "ate", "nat", "bat"],), "special:anagram_groups"),
        ),
    ),
    AlgoCase(
        id="coin_change",
        title="零钱兑换",
        difficulty="medium",
        tags=("dp",),
        prompt="coin_change(coins, amount)->int：凑成 amount 最少硬币数；不能则 -1。",
        entry="coin_change",
        cases=(
            (([1, 2, 5], 11), 3),
            (([2], 3), -1),
            (([1], 0), 0),
        ),
    ),
    AlgoCase(
        id="house_robber",
        title="打家劫舍",
        difficulty="medium",
        tags=("dp",),
        prompt="house_robber(nums)->int：不能抢相邻房，最大金额。",
        entry="house_robber",
        cases=(
            (([1, 2, 3, 1],), 4),
            (([2, 7, 9, 3, 1],), 12),
            (([2, 1, 1, 2],), 4),
        ),
    ),
    AlgoCase(
        id="number_of_islands",
        title="岛屿数量",
        difficulty="medium",
        tags=("graph", "bfs"),
        prompt="num_islands(grid)->int：'1' 陆地 '0' 水，四连通岛屿数；可改 grid。",
        entry="num_islands",
        cases=(
            (
                (
                    [
                        ["1", "1", "1", "1", "0"],
                        ["1", "1", "0", "1", "0"],
                        ["1", "1", "0", "0", "0"],
                        ["0", "0", "0", "0", "0"],
                    ],
                ),
                1,
            ),
            (
                (
                    [
                        ["1", "1", "0", "0", "0"],
                        ["1", "1", "0", "0", "0"],
                        ["0", "0", "1", "0", "0"],
                        ["0", "0", "0", "1", "1"],
                    ],
                ),
                3,
            ),
        ),
    ),
    AlgoCase(
        id="course_schedule",
        title="课程表（能否学完）",
        difficulty="medium",
        tags=("graph", "topo"),
        prompt="can_finish(num_courses, prerequisites)->bool：prereq[i]=[a,b] 表示 b→a。",
        entry="can_finish",
        cases=(
            ((2, [[1, 0]]), True),
            ((2, [[1, 0], [0, 1]]), False),
            ((1, []), True),
        ),
    ),
    AlgoCase(
        id="search_rotated",
        title="搜索旋转排序数组",
        difficulty="medium",
        tags=("binary_search",),
        prompt="search_rotated(nums, target)->int：旋转升序数组中找 target，无则 -1；O(log n)。",
        entry="search_rotated",
        cases=(
            (([4, 5, 6, 7, 0, 1, 2], 0), 4),
            (([4, 5, 6, 7, 0, 1, 2], 3), -1),
            (([1], 0), -1),
        ),
    ),
    AlgoCase(
        id="jump_game",
        title="跳跃游戏",
        difficulty="medium",
        tags=("greedy",),
        prompt="can_jump(nums)->bool：从下标 0 能否到最后；nums[i] 为最远跳步。",
        entry="can_jump",
        cases=(
            (([2, 3, 1, 1, 4],), True),
            (([3, 2, 1, 0, 4],), False),
            (([0],), True),
        ),
    ),
    AlgoCase(
        id="unique_paths",
        title="不同路径",
        difficulty="medium",
        tags=("dp",),
        prompt="unique_paths(m, n)->int：m×n 网格仅向右/下，从左上到右下路径数。",
        entry="unique_paths",
        cases=(((3, 7), 28), ((3, 2), 3), ((1, 1), 1)),
    ),
    AlgoCase(
        id="majority_element",
        title="多数元素",
        difficulty="easy",
        tags=("array",),
        prompt="majority_element(nums)->int：出现次数 > n/2 的元素（保证存在）。",
        entry="majority_element",
        cases=(
            (([3, 2, 3],), 3),
            (([2, 2, 1, 1, 1, 2, 2],), 2),
        ),
    ),
    AlgoCase(
        id="missing_number",
        title="丢失的数字",
        difficulty="easy",
        tags=("array", "math"),
        prompt="missing_number(nums)->int：含 0..n 中 n 个数，缺哪一个。",
        entry="missing_number",
        cases=(
            (([3, 0, 1],), 2),
            (([0, 1],), 2),
            (([9, 6, 4, 2, 3, 5, 7, 0, 1],), 8),
        ),
    ),
    AlgoCase(
        id="single_number",
        title="只出现一次的数字",
        difficulty="easy",
        tags=("bit",),
        prompt="single_number(nums)->int：其余均出现两次，找出只出现一次的。",
        entry="single_number",
        cases=(
            (([2, 2, 1],), 1),
            (([4, 1, 2, 1, 2],), 4),
        ),
    ),
    AlgoCase(
        id="move_zeroes",
        title="移动零",
        difficulty="easy",
        tags=("array", "two_pointers"),
        prompt="move_zeroes(nums)->list[int]：把 0 移到末尾保持非零相对顺序（返回新列表亦可）。",
        entry="move_zeroes",
        cases=(
            (([0, 1, 0, 3, 12],), [1, 3, 12, 0, 0]),
            (([0],), [0]),
        ),
    ),
    AlgoCase(
        id="intersection_two_arrays",
        title="两个数组的交集",
        difficulty="easy",
        tags=("hash",),
        prompt="intersection(a, b)->list[int]：交集去重，顺序不限。",
        entry="intersection",
        cases=(
            (([1, 2, 2, 1], [2, 2]), "special:set_eq:[2]"),
            (([4, 9, 5], [9, 4, 9, 8, 4]), "special:set_eq:[4,9]"),
        ),
    ),
    AlgoCase(
        id="ransom_note",
        title="赎金信",
        difficulty="easy",
        tags=("hash", "string"),
        prompt="can_construct(ransom, magazine)->bool：杂志字母能否组成赎金信（每字母用一次）。",
        entry="can_construct",
        cases=(
            (("a", "b"), False),
            (("aa", "ab"), False),
            (("aa", "aab"), True),
        ),
    ),
]
