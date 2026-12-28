import pytest
from taskflow import schedule_batches

def test_schedule_batches():
    deps = {'d': ['a', 'b'], 'c': [], 'b': [], 'a': [], 'e': ['c']}
    batches = schedule_batches(deps, max_concurrency=2)
    assert batches == [['a', 'b'], ['c', 'd'], ['e']]
    with pytest.raises(ValueError):
        schedule_batches(deps, max_concurrency=0)
