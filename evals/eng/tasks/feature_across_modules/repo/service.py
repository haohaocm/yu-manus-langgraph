"""订单服务。"""

from models import Order


def order_total(order: Order) -> float:
    """订单总价（单价 × 数量求和），保留两位小数。"""
    return round(sum(i.price * i.qty for i in order.items), 2)
