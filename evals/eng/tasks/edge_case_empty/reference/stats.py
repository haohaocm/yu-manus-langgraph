"""简单统计。"""


def _clean(values):
    """去掉 None；values 本身为 None 时返回空列表。"""
    return [v for v in (values or []) if v is not None]


def mean(values):
    """返回平均值；没有有效元素时返回 None。"""
    vals = _clean(values)
    if not vals:
        return None
    return sum(vals) / len(vals)


def summarize(values):
    """返回 count / mean / max / min 摘要；没有有效元素时各项为 None、count 为 0。"""
    vals = _clean(values)
    if not vals:
        return {"count": 0, "mean": None, "max": None, "min": None}
    return {"count": len(vals), "mean": mean(vals), "max": max(vals), "min": min(vals)}
