from taskflow import CancelToken, run_cancellable_dag

def test_cancel_mid_run_and_counts():
    token = CancelToken()
    ran = []
    def step_a():
        ran.append('a')
        token.cancel()
    def step_other(name):
        def _fn():
            ran.append(name)
        return _fn
    deps = {'a': [], 'b': ['a'], 'c': ['b']}
    runners = {'a': step_a, 'b': step_other('b'), 'c': step_other('c')}
    s = run_cancellable_dag(deps, runners, token)
    assert s.statuses == {'a': 'SUCCEEDED', 'b': 'CANCELLED', 'c': 'CANCELLED'}
    assert (s.succeeded, s.failed, s.skipped, s.cancelled) == (1, 0, 0, 2)
    assert ran == ['a']
