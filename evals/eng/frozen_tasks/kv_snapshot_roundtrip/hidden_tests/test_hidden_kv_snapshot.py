import json, pytest
from kvstore import dump_snapshot, load_snapshot

def test_snapshot_ttl_and_checksum():
    entries = {'a': (1, 110.0), 'b': (2, 95.0), 'c': (3, None)}
    raw = dump_snapshot(entries, now=100.0)
    restored = load_snapshot(raw, now=200.0)
    assert set(restored.keys()) == {'a', 'c'}
    assert restored['a'] == (1, 210.0)
    assert restored['c'] == (3, None)
    tampered = json.loads(raw)
    tampered['items'][0]['value'] = 999
    with pytest.raises(ValueError):
        load_snapshot(json.dumps(tampered), now=200.0)
