"""区间合并。"""


def merge_intervals(intervals):
    """
    合并重叠或首尾相接的闭区间，返回按起点排序的新列表。

    例：[[1, 3], [2, 6], [8, 10]] -> [[1, 6], [8, 10]]；[[1, 2], [2, 3]] -> [[1, 3]]
    """
    result = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result
