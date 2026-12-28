from __future__ import annotations
from typing import Any

def scan(store: dict[str, Any], prefix: str = '', limit: int | None = None) -> list[tuple[str, Any]]:
    items = [(k, v) for k, v in store.items() if k.startswith(prefix)]
    if limit:
        return items[:limit]
    return items
