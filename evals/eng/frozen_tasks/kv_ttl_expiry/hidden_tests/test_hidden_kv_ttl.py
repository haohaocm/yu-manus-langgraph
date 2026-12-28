from kvstore import KVStore

def test_ttl_expiry_and_zero_ttl():
    now = [100.0]
    store = KVStore(clock=lambda: now[0])
    store.set('a', 1, ttl=5.0)
    store.set('b', 2, ttl=0.0)
    store.set('c', 3)
    assert store.get('a') == 1
    assert store.get('b', 'miss') == 'miss'
    assert store.keys() == ['a', 'c']
    now[0] = 105.0
    assert store.get('a', 'gone') == 'gone'
    assert store.keys() == ['c']
