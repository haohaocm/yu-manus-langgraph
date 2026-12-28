from __future__ import annotations
from typing import Any

MISSING = object()

class CASStore:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._versions: dict[str, int] = {}

    def get(self, key: str) -> Any:
        return self._values.get(key, MISSING)

    def version(self, key: str) -> int:
        return self._versions.get(key, 0)

    def compare_and_swap(self, key: str, expected: Any, new_value: Any) -> tuple[bool, int]:
        cur = self._values.get(key)
        if cur != expected:
            return False, self._versions.get(key, 0)
        self._values[key] = new_value
        return True, self._versions.get(key, 0)
