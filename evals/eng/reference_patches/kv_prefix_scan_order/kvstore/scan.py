from __future__ import annotations
from typing import Any

def scan(store: dict[str, Any], prefix: str = '', limit: int | None = None) -> list[tuple[str, Any]]:
    if limit is not None and limit < 0:
        raise ValueError('limit must be >= 0')
    items = sorted((k, v) for k, v in store.items() if k.startswith(prefix))
    if limit is not None:
        return items[:limit]
    return items
