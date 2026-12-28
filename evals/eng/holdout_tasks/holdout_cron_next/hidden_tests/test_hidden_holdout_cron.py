import pytest
from cronkit import expand_field

def test_expand_cron_field():
    assert expand_field('*/15', 0, 59) == [0, 15, 30, 45]
    assert expand_field('1,3-5,10-14/2', 0, 59) == [1, 3, 4, 5, 10, 12, 14]
    with pytest.raises(ValueError):
        expand_field('*/0', 0, 59)
    with pytest.raises(ValueError):
        expand_field('60', 0, 59)
