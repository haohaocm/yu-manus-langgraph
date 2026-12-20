import pytest

from temperature import c_to_f, f_to_c


@pytest.mark.parametrize("c,f", [(0, 32), (100, 212), (-40, -40), (37, 98.6)])
def test_c_to_f(c, f):
    assert c_to_f(c) == pytest.approx(f)


@pytest.mark.parametrize("c", [-10, 0, 25.5, 100])
def test_round_trip(c):
    assert f_to_c(c_to_f(c)) == pytest.approx(c)
