import pytest

from pager import page_count, paginate


def test_uneven():
    assert paginate([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]


def test_even():
    assert paginate([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]


def test_empty():
    assert paginate([], 3) == []


def test_single_page():
    assert paginate([1, 2], 5) == [[1, 2]]


def test_page_count():
    assert page_count(5, 2) == 3
    assert page_count(4, 2) == 2
    assert page_count(0, 2) == 0
    assert page_count(1, 10) == 1


def test_invalid_page_size():
    with pytest.raises(ValueError):
        paginate([1], 0)
    with pytest.raises(ValueError):
        page_count(3, -1)
