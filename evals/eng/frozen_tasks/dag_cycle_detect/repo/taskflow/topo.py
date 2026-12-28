from __future__ import annotations

class CycleError(ValueError):
    pass

def toposort(deps: dict[str, list[str]]) -> list[str]:
    order: list[str] = []
    for node in deps:
        if not deps[node]:
            order.append(node)
    return order
