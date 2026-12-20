"""价格表与计价。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from shop.cart import Cart

PRICES = {"apple": 3, "banana": 2, "milk": 5}


def price_of(item):
    """单价；未知商品抛 KeyError。"""
    return PRICES[item]


def cart_total(cart: Cart):
    """计算购物车总价。"""
    return sum(price_of(name) * qty for name, qty in cart.items.items())
