"""简单分页工具。"""


def paginate(items, page_size):
    """把 items 按 page_size 切成多页，返回页列表（最后一页可以不满）。"""
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    pages = []
    for start in range(0, len(items), page_size):
        pages.append(items[start:start + page_size])
    return pages


def page_count(total, page_size):
    """总条数 total 按 page_size 分页后的页数。"""
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    return (total + page_size - 1) // page_size
