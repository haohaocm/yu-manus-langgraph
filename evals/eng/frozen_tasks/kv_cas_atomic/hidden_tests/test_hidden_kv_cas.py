from kvstore import CASStore, MISSING

def test_cas_missing_vs_none_and_versions():
    s = CASStore()
    assert s.compare_and_swap('k', None, 'v1') == (False, 0)
    assert s.compare_and_swap('k', MISSING, None) == (True, 1)
    assert s.get('k') is None
    assert s.compare_and_swap('k', MISSING, 'v2') == (False, 1)
    assert s.compare_and_swap('k', None, 'v2') == (True, 2)
    assert s.get('k') == 'v2' and s.version('k') == 2
