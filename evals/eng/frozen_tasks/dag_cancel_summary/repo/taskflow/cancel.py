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
    return RunSummary({}, 0, 0, 0, 0)
