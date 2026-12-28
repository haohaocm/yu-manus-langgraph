import pytest
from kvstore import scan

def test_scan_order_and_limit():
    data = {'u:3': 3, 'u:1': 1, 'a:1': 0, 'u:2': 2}
    assert scan(data, 'u:') == [('u:1', 1), ('u:2', 2), ('u:3', 3)]
    assert scan(data, 'u:', limit=2) == [('u:1', 1), ('u:2', 2)]
    assert scan(data, 'u:', limit=0) == []
    with pytest.raises(ValueError):
        scan(data, 'u:', limit=-1)
