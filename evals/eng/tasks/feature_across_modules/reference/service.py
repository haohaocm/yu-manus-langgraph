"""订单服务。"""

from models import Order

DISCOUNTS = {"SAVE10": 0.10, "HALF": 0.50}


def order_total(order: Order) -> float:
    """订单总价（单价 × 数量求和），按折扣码打折后保留两位小数；未知折扣码抛 ValueError。"""
    total = sum(i.price * i.qty for i in order.items)
    code = order.discount_code
    if code is not None:
        if code not in DISCOUNTS:
            raise ValueError(f"unknown discount code: {code}")
        total *= 1 - DISCOUNTS[code]
    return round(total, 2)
