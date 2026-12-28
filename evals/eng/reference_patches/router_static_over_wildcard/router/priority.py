from __future__ import annotations

class PriorityRouter:
    def __init__(self) -> None:
        self._routes: list[tuple[str, str]] = []

    def add(self, pattern: str, name: str) -> None:
        self._routes.append((pattern, name))

    def _match(self, pattern: str, path: str) -> tuple[tuple[int, ...], dict[str, str]] | None:
        p_segs = [s for s in pattern.strip('/').split('/') if s]
        s_segs = [s for s in path.strip('/').split('/') if s]
        params: dict[str, str] = {}
        scores: list[int] = []
        for i, ps in enumerate(p_segs):
            if ps.startswith('{') and ps.endswith(':path}'):
                if i >= len(s_segs):
                    return None
                key = ps[1:-6]
                params[key] = '/'.join(s_segs[i:])
                scores.append(1)
                return tuple(scores), params
            if i >= len(s_segs):
                return None
            if ps.startswith('{') and ps.endswith('}'):
                params[ps[1:-1]] = s_segs[i]
                scores.append(2)
            elif ps == s_segs[i]:
                scores.append(3)
            else:
                return None
        if len(s_segs) != len(p_segs):
            return None
        return tuple(scores), params

    def resolve(self, path: str) -> tuple[str, dict[str, str]] | None:
        best: tuple[tuple[int, ...], str, dict[str, str]] | None = None
        for pat, name in self._routes:
            m = self._match(pat, path)
            if m is None:
                continue
            score, params = m
            if best is None or score > best[0]:
                best = (score, name, params)
        if best is None:
            return None
        return best[1], best[2]
