from __future__ import annotations

def schedule_batches(deps: dict[str, list[str]], max_concurrency: int) -> list[list[str]]:
    if max_concurrency < 1:
        raise ValueError('max_concurrency must be >= 1')
    remaining = {k: set(v) for k, v in deps.items()}
    done: set[str] = set()
    batches: list[list[str]] = []
    while remaining:
        ready = sorted(k for k, reqs in remaining.items() if reqs <= done)
        if not ready:
            raise ValueError('cycle or missing dependency')
        batch = ready[:max_concurrency]
        batches.append(batch)
        for item in batch:
            done.add(item)
            remaining.pop(item)
    return batches
