from taskflow import execute_dag

def test_skip_cascade_preserves_independent_branch():
    called = []
    def ok(name):
        def _fn():
            called.append(name)
        return _fn
    def fail():
        called.append('a')
        raise RuntimeError('boom')
    deps = {'a': [], 'b': ['a'], 'c': ['b'], 'x': [], 'y': ['x']}
    runners = {'a': fail, 'b': ok('b'), 'c': ok('c'), 'x': ok('x'), 'y': ok('y')}
    st = execute_dag(deps, runners)
    assert st == {'a': 'FAILED', 'b': 'SKIPPED', 'c': 'SKIPPED', 'x': 'SUCCEEDED', 'y': 'SUCCEEDED'}
    assert 'b' not in called and 'c' not in called
