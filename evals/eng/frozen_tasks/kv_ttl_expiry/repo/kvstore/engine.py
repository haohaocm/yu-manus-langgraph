from __future__ import annotations
import time
from typing import Any, Callable

class KVStore:
    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._data: dict[str, tuple[Any, float | None]] = {}

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        expires = None if ttl is None else self._clock() + ttl
        self._data[key] = (value, expires)

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self._data:
            return default
        return self._data[key][0]

    def keys(self) -> list[str]:
        return sorted(self._data.keys())
