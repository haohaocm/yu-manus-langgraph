from __future__ import annotations
from typing import Any, Callable

def execute_dag(deps: dict[str, list[str]], runners: dict[str, Callable[[], Any]]) -> dict[str, str]:
    status: dict[str, str] = {}
    for node in sorted(deps):
        try:
            runners[node]()
            status[node] = 'SUCCEEDED'
        except Exception:
            status[node] = 'FAILED'
    return status
