"""订单数据模型。"""

from dataclasses import dataclass, field


@dataclass
class LineItem:
    """订单行：商品名、单价、数量。"""

    name: str
    price: float
    qty: int = 1


@dataclass
class Order:
    """订单；discount_code 为可选折扣码。"""

    order_id: str
    items: list[LineItem] = field(default_factory=list)
    discount_code: str | None = None
