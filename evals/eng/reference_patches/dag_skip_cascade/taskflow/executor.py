from __future__ import annotations
from typing import Any, Callable

def execute_dag(deps: dict[str, list[str]], runners: dict[str, Callable[[], Any]]) -> dict[str, str]:
    status: dict[str, str] = {}
    pending = {k: set(v) for k, v in deps.items()}
    while pending:
        ready = sorted(k for k, reqs in pending.items() if all(r in status for r in reqs))
        if not ready:
            raise ValueError('cycle in dag')
        for node in ready:
            reqs = pending.pop(node)
            if any(status[r] in {'FAILED', 'SKIPPED'} for r in reqs):
                status[node] = 'SKIPPED'
                continue
            try:
                runners[node]()
                status[node] = 'SUCCEEDED'
            except Exception:
                status[node] = 'FAILED'
    return status
