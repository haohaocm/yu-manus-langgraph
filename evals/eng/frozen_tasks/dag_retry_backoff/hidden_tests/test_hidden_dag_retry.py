import pytest
from taskflow import FatalError, TransientError, run_with_retry

def test_retry_backoff_and_fatal():
    sleeps = []
    calls = [0]
    def flaky():
        calls[0] += 1
        if calls[0] <= 3:
            raise TransientError('temp')
        return 'ok'
    res = run_with_retry(flaky, max_retries=3, base_delay=1.0, max_delay=2.5, sleep_fn=sleeps.append)
    assert res == 'ok' and sleeps == [1.0, 2.0, 2.5]
    sleeps2 = []
    with pytest.raises(FatalError):
        run_with_retry(lambda: (_ for _ in ()).throw(FatalError('bad')), max_retries=3, sleep_fn=sleeps2.append)
    assert sleeps2 == []
