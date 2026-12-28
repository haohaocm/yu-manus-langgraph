import pytest
from taskflow import CycleError, toposort

def test_toposort_valid_and_cycle():
    assert toposort({'c': ['a', 'b'], 'b': ['a'], 'a': []}) == ['a', 'b', 'c']
    assert toposort({'b': [], 'a': []}) == ['a', 'b']
    with pytest.raises(CycleError) as ei:
        toposort({'a': ['b'], 'b': ['c'], 'c': ['a']})
    assert 'a' in str(ei.value)
