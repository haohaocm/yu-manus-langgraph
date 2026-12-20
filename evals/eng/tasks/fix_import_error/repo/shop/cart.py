"""购物车。"""

from shop.pricing import price_of


class Cart:
    """记录商品与数量。"""

    def __init__(self):
        self.items = {}

    def add(self, item, qty=1):
        """加入商品（未知商品抛 KeyError），返回 self 便于链式调用。"""
        price_of(item)
        self.items[item] = self.items.get(item, 0) + qty
        return self

    def total(self):
        """总价。"""
        return sum(price_of(name) * qty for name, qty in self.items.items())
