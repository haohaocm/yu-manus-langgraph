"""算法题参考解（离线 pytest 用；非 Agent 运行时依赖）。"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from typing import Any


def two_sum(nums: list[int], target: int) -> list[int]:
    """返回和为 target 的两个下标。"""
    seen: dict[int, int] = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x], i]
        seen[x] = i
    raise ValueError("no solution")


def contains_duplicate(nums: list[int]) -> bool:
    """是否存在重复元素。"""
    return len(nums) != len(set(nums))


def valid_anagram(s: str, t: str) -> bool:
    """判断异位词。"""
    return Counter(s) == Counter(t)


def valid_parentheses(s: str) -> bool:
    """括号匹配。"""
    pairs = {")": "(", "]": "[", "}": "{"}
    st: list[str] = []
    for ch in s:
        if ch in "([{":
            st.append(ch)
        else:
            if not st or st[-1] != pairs.get(ch):
                return False
            st.pop()
    return not st


def max_profit(prices: list[int]) -> int:
    """一笔买卖最大利润。"""
    best = 0
    lo = prices[0] if prices else 0
    for p in prices:
        lo = min(lo, p)
        best = max(best, p - lo)
    return best


def max_subarray(nums: list[int]) -> int:
    """最大子数组和。"""
    best = cur = nums[0]
    for x in nums[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    return best


def climbing_stairs(n: int) -> int:
    """爬楼梯方法数。"""
    if n <= 2:
        return n
    a, b = 1, 2
    for _ in range(3, n + 1):
        a, b = b, a + b
    return b


def binary_search(nums: list[int], target: int) -> int:
    """二分查找。"""
    lo, hi = 0, len(nums) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if nums[mid] == target:
            return mid
        if nums[mid] < target:
            lo = mid + 1
        else:
            hi = mid - 1
    return -1


def reverse_string(s: list[str]) -> list[str]:
    """返回反转后的字符列表。"""
    return list(reversed(s))


def valid_palindrome(s: str) -> bool:
    """忽略非字母数字的回文判断。"""
    chars = [c.lower() for c in s if c.isalnum()]
    return chars == chars[::-1]


def merge_sorted(a: list[int], b: list[int]) -> list[int]:
    """合并两升序列表。"""
    i = j = 0
    out: list[int] = []
    while i < len(a) and j < len(b):
        if a[i] <= b[j]:
            out.append(a[i])
            i += 1
        else:
            out.append(b[j])
            j += 1
    out.extend(a[i:])
    out.extend(b[j:])
    return out


def invert_tree_levels(levels: list[int | None]) -> list[int | None]:
    """
    层序数组表示的二叉树翻转后的层序。

    先按索引建父子关系，递归交换左右子树，再 BFS 导出层序（与输入等长，缺子为 None 不强制补尾）。
    本目录用例均为满层、无空洞，导出为同长度列表。
    """
    if not levels:
        return []

    class _Node:
        __slots__ = ("val", "left", "right")

        def __init__(self, val: int | None) -> None:
            self.val = val
            self.left = None
            self.right = None

    nodes = [_Node(v) for v in levels]
    n = len(nodes)
    for i in range(n):
        li, ri = 2 * i + 1, 2 * i + 2
        if li < n:
            nodes[i].left = nodes[li]
        if ri < n:
            nodes[i].right = nodes[ri]

    def _invert(node: _Node | None) -> _Node | None:
        if node is None or node.val is None:
            return node
        node.left, node.right = _invert(node.right), _invert(node.left)
        return node

    root = _invert(nodes[0])
    out: list[int | None] = []
    q: deque[Any] = deque([root])
    while q and len(out) < n:
        cur = q.popleft()
        if cur is None:
            out.append(None)
            q.append(None)
            q.append(None)
            continue
        out.append(cur.val)
        q.append(cur.left)
        q.append(cur.right)
    return out[:n]


def max_depth_levels(levels: list[Any]) -> int:
    """由层序（可含 None）计算深度。"""
    if not levels or levels[0] is None:
        return 0
    depth = 0
    q: deque[tuple[int, int]] = deque([(0, 1)])
    while q:
        idx, d = q.popleft()
        depth = max(depth, d)
        for child in (2 * idx + 1, 2 * idx + 2):
            if child < len(levels) and levels[child] is not None:
                q.append((child, d + 1))
    return depth


def product_except_self(nums: list[int]) -> list[int]:
    """除自身外乘积。"""
    n = len(nums)
    out = [1] * n
    left = 1
    for i in range(n):
        out[i] = left
        left *= nums[i]
    right = 1
    for i in range(n - 1, -1, -1):
        out[i] *= right
        right *= nums[i]
    return out


def three_sum(nums: list[int]) -> list[list[int]]:
    """三数之和为 0。"""
    nums = sorted(nums)
    res: list[list[int]] = []
    n = len(nums)
    for i in range(n):
        if i and nums[i] == nums[i - 1]:
            continue
        lo, hi = i + 1, n - 1
        while lo < hi:
            s = nums[i] + nums[lo] + nums[hi]
            if s == 0:
                res.append([nums[i], nums[lo], nums[hi]])
                lo += 1
                hi -= 1
                while lo < hi and nums[lo] == nums[lo - 1]:
                    lo += 1
                while lo < hi and nums[hi] == nums[hi + 1]:
                    hi -= 1
            elif s < 0:
                lo += 1
            else:
                hi -= 1
    return res


def length_of_longest_substring(s: str) -> int:
    """无重复最长子串长度。"""
    last: dict[str, int] = {}
    start = best = 0
    for i, ch in enumerate(s):
        if ch in last and last[ch] >= start:
            start = last[ch] + 1
        last[ch] = i
        best = max(best, i - start + 1)
    return best


def group_anagrams(strs: list[str]) -> list[list[str]]:
    """异位词分组。"""
    buckets: dict[tuple[int, ...], list[str]] = defaultdict(list)
    for w in strs:
        key = tuple(sorted(Counter(w).items()))
        buckets[key].append(w)
    return list(buckets.values())


def coin_change(coins: list[int], amount: int) -> int:
    """最少硬币数。"""
    inf = amount + 1
    dp = [0] + [inf] * amount
    for a in range(1, amount + 1):
        for c in coins:
            if c <= a:
                dp[a] = min(dp[a], dp[a - c] + 1)
    return dp[amount] if dp[amount] <= amount else -1


def house_robber(nums: list[int]) -> int:
    """打家劫舍。"""
    prev = cur = 0
    for x in nums:
        prev, cur = cur, max(cur, prev + x)
    return cur


def num_islands(grid: list[list[str]]) -> int:
    """岛屿数量（会改 grid）。"""
    if not grid:
        return 0
    rows, cols = len(grid), len(grid[0])
    count = 0

    def sink(r: int, c: int) -> None:
        if r < 0 or c < 0 or r >= rows or c >= cols or grid[r][c] != "1":
            return
        grid[r][c] = "0"
        sink(r + 1, c)
        sink(r - 1, c)
        sink(r, c + 1)
        sink(r, c - 1)

    for i in range(rows):
        for j in range(cols):
            if grid[i][j] == "1":
                count += 1
                sink(i, j)
    return count


def can_finish(num_courses: int, prerequisites: list[list[int]]) -> bool:
    """课程表能否学完。"""
    graph: list[list[int]] = [[] for _ in range(num_courses)]
    indeg = [0] * num_courses
    for a, b in prerequisites:
        graph[b].append(a)
        indeg[a] += 1
    q = deque([i for i, d in enumerate(indeg) if d == 0])
    seen = 0
    while q:
        u = q.popleft()
        seen += 1
        for v in graph[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    return seen == num_courses


def search_rotated(nums: list[int], target: int) -> int:
    """旋转数组搜索。"""
    lo, hi = 0, len(nums) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if nums[mid] == target:
            return mid
        if nums[lo] <= nums[mid]:
            if nums[lo] <= target < nums[mid]:
                hi = mid - 1
            else:
                lo = mid + 1
        else:
            if nums[mid] < target <= nums[hi]:
                lo = mid + 1
            else:
                hi = mid - 1
    return -1


def can_jump(nums: list[int]) -> bool:
    """跳跃游戏。"""
    reach = 0
    for i, step in enumerate(nums):
        if i > reach:
            return False
        reach = max(reach, i + step)
    return True


def unique_paths(m: int, n: int) -> int:
    """网格路径数。"""
    dp = [1] * n
    for _ in range(1, m):
        for j in range(1, n):
            dp[j] += dp[j - 1]
    return dp[-1]


def majority_element(nums: list[int]) -> int:
    """多数元素（Boyer-Moore）。"""
    cand = None
    cnt = 0
    for x in nums:
        if cnt == 0:
            cand = x
        cnt += 1 if x == cand else -1
    return int(cand)


def missing_number(nums: list[int]) -> int:
    """丢失的数字。"""
    n = len(nums)
    return n * (n + 1) // 2 - sum(nums)


def single_number(nums: list[int]) -> int:
    """只出现一次的数字。"""
    x = 0
    for v in nums:
        x ^= v
    return x


def move_zeroes(nums: list[int]) -> list[int]:
    """移动零到末尾。"""
    out = [x for x in nums if x != 0]
    out.extend([0] * (len(nums) - len(out)))
    return out


def intersection(a: list[int], b: list[int]) -> list[int]:
    """两数组交集去重。"""
    return list(set(a) & set(b))


def can_construct(ransom: str, magazine: str) -> bool:
    """赎金信。"""
    need = Counter(ransom)
    have = Counter(magazine)
    return all(have[c] >= n for c, n in need.items())


def get_entry(name: str):
    """按 catalog.entry 名取参考解函数。"""
    fn = globals().get(name)
    if not callable(fn):
        raise KeyError(f"unknown algo entry: {name}")
    return fn
