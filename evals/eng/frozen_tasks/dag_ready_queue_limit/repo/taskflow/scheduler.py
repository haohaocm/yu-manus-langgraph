from __future__ import annotations

def schedule_batches(deps: dict[str, list[str]], max_concurrency: int) -> list[list[str]]:
    return [list(deps.keys())]
