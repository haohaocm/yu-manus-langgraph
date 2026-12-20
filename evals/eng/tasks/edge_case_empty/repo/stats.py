"""简单统计。"""


def mean(values):
    """返回平均值。"""
    return sum(values) / len(values)


def summarize(values):
    """返回 count / mean / max / min 摘要。"""
    return {
        "count": len(values),
        "mean": mean(values),
        "max": max(values),
        "min": min(values),
    }
