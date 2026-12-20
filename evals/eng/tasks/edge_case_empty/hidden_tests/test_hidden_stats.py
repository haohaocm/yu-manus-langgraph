import pytest

from stats import mean, summarize

EMPTY = {"count": 0, "mean": None, "max": None, "min": None}


def test_mean_normal():
    assert mean([1, 2, 3, 4]) == pytest.approx(2.5)


@pytest.mark.parametrize("values", [None, [], [None, None]])
def test_mean_empty(values):
    assert mean(values) is None


def test_mean_ignores_none():
    assert mean([2, None, 4]) == pytest.approx(3)


def test_summarize_normal():
    assert summarize([3, 1, None, 2]) == {"count": 3, "mean": 2, "max": 3, "min": 1}


@pytest.mark.parametrize("values", [None, [], [None]])
def test_summarize_empty(values):
    assert summarize(values) == EMPTY
