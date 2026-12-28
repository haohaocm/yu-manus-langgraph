from __future__ import annotations
import json
from typing import Any

def dump_snapshot(entries: dict[str, tuple[Any, float | None]], now: float) -> str:
    return json.dumps({k: v for k, (v, _) in entries.items()})

def load_snapshot(raw: str, now: float) -> dict[str, tuple[Any, float | None]]:
    data = json.loads(raw)
    return {k: (v, None) for k, v in data.items()}
