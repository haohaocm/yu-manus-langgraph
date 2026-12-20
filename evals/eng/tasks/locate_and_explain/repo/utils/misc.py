"""杂项工具（与重试无关）。"""

# 注意：这里的 RETRY_LIMIT_DOC 只是文档字符串里的说明，不是常量本身
RETRY_LIMIT_DOC = "重试上限见 core/constants.py"


def clamp(value, low, high):
    """把 value 限制在 [low, high]。"""
    return max(low, min(high, value))
