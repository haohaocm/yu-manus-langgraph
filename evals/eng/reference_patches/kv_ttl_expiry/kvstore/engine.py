from __future__ import annotations
import time
from typing import Any, Callable

class KVStore:
    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._data: dict[str, tuple[Any, float | None]] = {}

    def _purge_expired(self) -> None:
        now = self._clock()
        expired = [k for k, (_, exp) in self._data.items() if exp is not None and now >= exp]
        for k in expired:
            self._data.pop(k, None)

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        if ttl is not None and ttl <= 0:
            self._data.pop(key, None)
            return
        expires = None if ttl is None else self._clock() + ttl
        self._data[key] = (value, expires)

    def get(self, key: str, default: Any = None) -> Any:
        entry = self._data.get(key)
        if entry is None:
            return default
        val, exp = entry
        if exp is not None and self._clock() >= exp:
            self._data.pop(key, None)
            return default
        return val

    def keys(self) -> list[str]:
        self._purge_expired()
        return sorted(self._data.keys())
