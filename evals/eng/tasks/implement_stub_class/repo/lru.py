"""最近最少使用（LRU）缓存。"""


class LRUCache:
    """容量固定的 LRU 缓存。"""

    def __init__(self, capacity):
        """capacity 必须是正整数，否则抛 ValueError。"""
        raise NotImplementedError

    def get(self, key, default=None):
        """返回 key 对应的值并把它标记为「最近使用」；不存在时返回 default。"""
        raise NotImplementedError

    def put(self, key, value):
        """
        写入或更新 key，并标记为「最近使用」。
        写入新 key 后若超出容量，淘汰最久未使用的 key。
        """
        raise NotImplementedError

    def __len__(self):
        """当前缓存条数。"""
        raise NotImplementedError

    def __contains__(self, key):
        """key 是否在缓存中（不改变使用顺序）。"""
        raise NotImplementedError
