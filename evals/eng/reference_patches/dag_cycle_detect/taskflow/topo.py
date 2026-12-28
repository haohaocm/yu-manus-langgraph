from __future__ import annotations
import heapq

class CycleError(ValueError):
    pass

def toposort(deps: dict[str, list[str]]) -> list[str]:
    nodes = set(deps.keys())
    for reqs in deps.values():
        nodes.update(reqs)
    indeg = {n: 0 for n in nodes}
    children: dict[str, list[str]] = {n: [] for n in nodes}
    for n, reqs in deps.items():
        for r in set(reqs):
            children[r].append(n)
            indeg[n] += 1
    heap = [n for n, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        cur = heapq.heappop(heap)
        order.append(cur)
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(heap, nxt)
    if len(order) != len(nodes):
        cyc = sorted(n for n, d in indeg.items() if d > 0)
        raise CycleError(f'dependency cycle detected involving: {cyc}')
    return order
