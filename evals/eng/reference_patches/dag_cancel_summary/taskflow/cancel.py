from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable

class CancelToken:
    def __init__(self) -> None:
        self.cancelled = False
    def cancel(self) -> None:
        self.cancelled = True

@dataclass
class RunSummary:
    statuses: dict[str, str]
    succeeded: int
    failed: int
    skipped: int
    cancelled: int

def run_cancellable_dag(
    deps: dict[str, list[str]],
    runners: dict[str, Callable[[], Any]],
    token: CancelToken,
) -> RunSummary:
    statuses: dict[str, str] = {}
    pending = {k: set(v) for k, v in deps.items()}
    while pending:
        if token.cancelled:
            for node in sorted(pending):
                statuses[node] = 'CANCELLED'
            break
        ready = sorted(k for k, reqs in pending.items() if all(r in statuses for r in reqs))
        if not ready:
            raise ValueError('cycle in dag')
        for node in ready:
            if token.cancelled:
                statuses[node] = 'CANCELLED'
                pending.pop(node, None)
                continue
            reqs = pending.pop(node)
            if any(statuses[r] in {'FAILED', 'SKIPPED'} for r in reqs):
                statuses[node] = 'SKIPPED'
                continue
            try:
                runners[node]()
                statuses[node] = 'SUCCEEDED'
            except Exception:
                statuses[node] = 'FAILED'
    vals = list(statuses.values())
    return RunSummary(
        statuses=statuses,
        succeeded=vals.count('SUCCEEDED'),
        failed=vals.count('FAILED'),
        skipped=vals.count('SKIPPED'),
        cancelled=vals.count('CANCELLED'),
    )
