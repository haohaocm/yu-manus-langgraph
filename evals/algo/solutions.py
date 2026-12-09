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


# ----- Hot100 medium -----


def max_area(height: list[int]) -> int:
    """盛最多水的容器。"""
    lo, hi = 0, len(height) - 1
    best = 0
    while lo < hi:
        best = max(best, min(height[lo], height[hi]) * (hi - lo))
        if height[lo] < height[hi]:
            lo += 1
        else:
            hi -= 1
    return best


def longest_palindrome(s: str) -> str:
    """最长回文子串（中心扩展；多解取先遇到的）。"""
    if not s:
        return ""
    start = end = 0

    def expand(l: int, r: int) -> tuple[int, int]:
        while l >= 0 and r < len(s) and s[l] == s[r]:
            l -= 1
            r += 1
        return l + 1, r - 1

    for i in range(len(s)):
        for l, r in (expand(i, i), expand(i, i + 1)):
            if r - l > end - start:
                start, end = l, r
    return s[start : end + 1]


def top_k_frequent(nums: list[int], k: int) -> list[int]:
    """频率前 k；同频较小值优先；结果按频率降序。"""
    cnt = Counter(nums)
    items = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))
    return [x for x, _ in items[:k]]


def combination_sum(candidates: list[int], target: int) -> list[list[int]]:
    """组合总和（可重复）。"""
    candidates = sorted(candidates)
    res: list[list[int]] = []

    def dfs(start: int, remain: int, path: list[int]) -> None:
        if remain == 0:
            res.append(path[:])
            return
        for i in range(start, len(candidates)):
            c = candidates[i]
            if c > remain:
                break
            path.append(c)
            dfs(i, remain - c, path)
            path.pop()

    dfs(0, target, [])
    return res


def permute(nums: list[int]) -> list[list[int]]:
    """全排列。"""
    res: list[list[int]] = []

    def dfs(path: list[int], used: list[bool]) -> None:
        if len(path) == len(nums):
            res.append(path[:])
            return
        for i, x in enumerate(nums):
            if used[i]:
                continue
            used[i] = True
            path.append(x)
            dfs(path, used)
            path.pop()
            used[i] = False

    dfs([], [False] * len(nums))
    return res


def sort_colors(nums: list[int]) -> list[int]:
    """颜色分类 0/1/2。"""
    a = list(nums)
    lo = mid = 0
    hi = len(a) - 1
    while mid <= hi:
        if a[mid] == 0:
            a[lo], a[mid] = a[mid], a[lo]
            lo += 1
            mid += 1
        elif a[mid] == 1:
            mid += 1
        else:
            a[mid], a[hi] = a[hi], a[mid]
            hi -= 1
    return a


def num_decodings(s: str) -> int:
    """解码方法数。"""
    if not s or s[0] == "0":
        return 0
    n = len(s)
    dp0, dp1 = 1, 1  # dp[i-2], dp[i-1]
    for i in range(1, n):
        cur = 0
        if s[i] != "0":
            cur += dp1
        two = int(s[i - 1 : i + 1])
        if 10 <= two <= 26:
            cur += dp0
        dp0, dp1 = dp1, cur
        if dp1 == 0:
            return 0
    return dp1


def spiral_order(matrix: list[list[int]]) -> list[int]:
    """螺旋遍历。"""
    if not matrix:
        return []
    res: list[int] = []
    top, bottom = 0, len(matrix) - 1
    left, right = 0, len(matrix[0]) - 1
    while top <= bottom and left <= right:
        for j in range(left, right + 1):
            res.append(matrix[top][j])
        top += 1
        for i in range(top, bottom + 1):
            res.append(matrix[i][right])
        right -= 1
        if top <= bottom:
            for j in range(right, left - 1, -1):
                res.append(matrix[bottom][j])
            bottom -= 1
        if left <= right:
            for i in range(bottom, top - 1, -1):
                res.append(matrix[i][left])
            left += 1
    return res


# ----- Hot100 hard -----


def trap(height: list[int]) -> int:
    """接雨水。"""
    if not height:
        return 0
    lo, hi = 0, len(height) - 1
    left_max = right_max = 0
    water = 0
    while lo < hi:
        if height[lo] < height[hi]:
            left_max = max(left_max, height[lo])
            water += left_max - height[lo]
            lo += 1
        else:
            right_max = max(right_max, height[hi])
            water += right_max - height[hi]
            hi -= 1
    return water


def min_window(s: str, t: str) -> str:
    """最小覆盖子串。"""
    if not t or not s:
        return ""
    need = Counter(t)
    missing = len(t)
    best_len = float("inf")
    best = (0, 0)
    left = 0
    window: Counter[str] = Counter()
    for right, ch in enumerate(s):
        window[ch] += 1
        if need[ch] > 0 and window[ch] <= need[ch]:
            missing -= 1
        while missing == 0 and left <= right:
            if right - left + 1 < best_len:
                best_len = right - left + 1
                best = (left, right + 1)
            out = s[left]
            window[out] -= 1
            if need[out] > 0 and window[out] < need[out]:
                missing += 1
            left += 1
    return "" if best_len == float("inf") else s[best[0] : best[1]]


def longest_valid_parentheses(s: str) -> int:
    """最长有效括号。"""
    best = 0
    st = [-1]
    for i, ch in enumerate(s):
        if ch == "(":
            st.append(i)
        else:
            st.pop()
            if not st:
                st.append(i)
            else:
                best = max(best, i - st[-1])
    return best


def min_distance(word1: str, word2: str) -> int:
    """编辑距离。"""
    m, n = len(word1), len(word2)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, n + 1):
            cur = dp[j]
            if word1[i - 1] == word2[j - 1]:
                dp[j] = prev
            else:
                dp[j] = 1 + min(prev, dp[j], dp[j - 1])
            prev = cur
    return dp[n]


def first_missing_positive(nums: list[int]) -> int:
    """缺失的第一个正数。"""
    a = list(nums)
    n = len(a)
    for i in range(n):
        while 1 <= a[i] <= n and a[a[i] - 1] != a[i]:
            j = a[i] - 1
            a[i], a[j] = a[j], a[i]
    for i in range(n):
        if a[i] != i + 1:
            return i + 1
    return n + 1


def largest_rectangle_area(heights: list[int]) -> int:
    """柱状图最大矩形。"""
    st: list[int] = []
    best = 0
    hs = heights + [0]
    for i, h in enumerate(hs):
        while st and hs[st[-1]] > h:
            height = hs[st.pop()]
            width = i if not st else i - st[-1] - 1
            best = max(best, height * width)
        st.append(i)
    return best


def find_median_sorted_arrays(nums1: list[int], nums2: list[int]) -> float:
    """两升序数组中位数（归并取中，测例规模小）。"""
    i = j = 0
    merged: list[int] = []
    while i < len(nums1) and j < len(nums2):
        if nums1[i] <= nums2[j]:
            merged.append(nums1[i])
            i += 1
        else:
            merged.append(nums2[j])
            j += 1
    merged.extend(nums1[i:])
    merged.extend(nums2[j:])
    m = len(merged)
    if m % 2:
        return float(merged[m // 2])
    return (merged[m // 2 - 1] + merged[m // 2]) / 2.0


def is_match(s: str, p: str) -> bool:
    """正则 '.' 与 '*' 匹配。"""
    m, n = len(s), len(p)
    dp = [[False] * (n + 1) for _ in range(m + 1)]
    dp[0][0] = True
    for j in range(2, n + 1):
        if p[j - 1] == "*":
            dp[0][j] = dp[0][j - 2]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if p[j - 1] == "*":
                dp[i][j] = dp[i][j - 2]
                if p[j - 2] in (s[i - 1], "."):
                    dp[i][j] = dp[i][j] or dp[i - 1][j]
            elif p[j - 1] in (s[i - 1], "."):
                dp[i][j] = dp[i - 1][j - 1]
    return dp[m][n]


def max_sliding_window(nums: list[int], k: int) -> list[int]:
    """滑动窗口最大值。"""
    if not nums or k <= 0:
        return []
    q: deque[int] = deque()
    out: list[int] = []
    for i, x in enumerate(nums):
        while q and q[0] <= i - k:
            q.popleft()
        while q and nums[q[-1]] <= x:
            q.pop()
        q.append(i)
        if i >= k - 1:
            out.append(nums[q[0]])
    return out


def max_path_sum_levels(levels: list[Any]) -> int:
    """层序二叉树最大路径和。"""
    if not levels or levels[0] is None:
        return 0

    class _Node:
        __slots__ = ("val", "left", "right")

        def __init__(self, val: int) -> None:
            self.val = val
            self.left = None
            self.right = None

    nodes: list[_Node | None] = []
    for v in levels:
        nodes.append(None if v is None else _Node(int(v)))
    n = len(nodes)
    for i, node in enumerate(nodes):
        if node is None:
            continue
        li, ri = 2 * i + 1, 2 * i + 2
        if li < n:
            node.left = nodes[li]
        if ri < n:
            node.right = nodes[ri]
    best = levels[0]

    def dfs(node: _Node | None) -> int:
        nonlocal best
        if node is None:
            return 0
        left = max(dfs(node.left), 0)
        right = max(dfs(node.right), 0)
        best = max(best, node.val + left + right)
        return node.val + max(left, right)

    dfs(nodes[0])
    return int(best)


def ladder_length(begin: str, end: str, word_list: list[str]) -> int:
    """单词接龙最短长度。"""
    words = set(word_list)
    if end not in words:
        return 0
    q: deque[tuple[str, int]] = deque([(begin, 1)])
    seen = {begin}
    while q:
        word, dist = q.popleft()
        if word == end:
            return dist
        for i in range(len(word)):
            for c in "abcdefghijklmnopqrstuvwxyz":
                nxt = word[:i] + c + word[i + 1 :]
                if nxt in words and nxt not in seen:
                    seen.add(nxt)
                    q.append((nxt, dist + 1))
    return 0


def total_n_queens(n: int) -> int:
    """N 皇后解的数量。"""
    cols: set[int] = set()
    diag1: set[int] = set()
    diag2: set[int] = set()
    count = 0

    def dfs(r: int) -> None:
        nonlocal count
        if r == n:
            count += 1
            return
        for c in range(n):
            if c in cols or (r - c) in diag1 or (r + c) in diag2:
                continue
            cols.add(c)
            diag1.add(r - c)
            diag2.add(r + c)
            dfs(r + 1)
            cols.remove(c)
            diag1.remove(r - c)
            diag2.remove(r + c)

    dfs(0)
    return count


def get_entry(name: str):
    """按 catalog.entry 名取参考解函数。"""
    fn = globals().get(name)
    if not callable(fn):
        raise KeyError(f"unknown algo entry: {name}")
    return fn

