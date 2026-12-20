import pytest

from models import LineItem, Order
from service import DISCOUNTS, order_total


def _items():
    return [LineItem("pen", 1.5, 4), LineItem("book", 12.0, 1)]


def test_no_discount_unchanged():
    assert order_total(Order("o1", _items())) == 18.0


def test_default_discount_is_none():
    assert Order("o2").discount_code is None


def test_save10():
    assert order_total(Order("o3", _items(), discount_code="SAVE10")) == 16.2


def test_half_rounding():
    order = Order("o4", [LineItem("x", 3.33, 1)], discount_code="HALF")
    assert order_total(order) == round(3.33 * 0.5, 2)


def test_unknown_code():
    with pytest.raises(ValueError):
        order_total(Order("o5", _items(), discount_code="FREE"))


def test_discount_table():
    assert DISCOUNTS == {"SAVE10": 0.10, "HALF": 0.50}
