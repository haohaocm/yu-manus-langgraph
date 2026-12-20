"""最近最少使用（LRU）缓存。"""

from collections import OrderedDict


class LRUCache:
    """容量固定的 LRU 缓存。"""

    def __init__(self, capacity):
        """capacity 必须是正整数，否则抛 ValueError。"""
        if not isinstance(capacity, int) or capacity <= 0:
            raise ValueError("capacity must be a positive int")
        self.capacity = capacity
        self._data = OrderedDict()

    def get(self, key, default=None):
        """返回 key 对应的值并把它标记为「最近使用」；不存在时返回 default。"""
        if key not in self._data:
            return default
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key, value):
        """
        写入或更新 key，并标记为「最近使用」。
        写入新 key 后若超出容量，淘汰最久未使用的 key。
        """
        self._data[key] = value
        self._data.move_to_end(key)
        if len(self._data) > self.capacity:
            self._data.popitem(last=False)

    def __len__(self):
        """当前缓存条数。"""
        return len(self._data)

    def __contains__(self, key):
        """key 是否在缓存中（不改变使用顺序）。"""
        return key in self._data
