from __future__ import annotations
import time
from typing import Any, Callable

class TransientError(RuntimeError):
    pass

class FatalError(RuntimeError):
    pass

def run_with_retry(
    fn: Callable[[], Any],
    *,
    max_retries: int = 2,
    base_delay: float = 0.5,
    max_delay: float = 5.0,
    retryable: tuple[type[BaseException], ...] = (TransientError,),
    sleep_fn: Callable[[float], None] | None = None,
) -> Any:
    sleeper = sleep_fn or time.sleep
    attempt = 0
    while True:
        try:
            return fn()
        except retryable:
            if attempt >= max_retries:
                raise
            delay = min(max_delay, base_delay * (2 ** attempt))
            sleeper(delay)
            attempt += 1
