from __future__ import annotations
from typing import Callable

class Router:
    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], Callable[[], str]] = {}

    def add(self, method: str, path: str, handler: Callable[[], str]) -> None:
        self._routes[(method.upper(), path)] = handler

    def dispatch(self, method: str, path: str) -> tuple[int, dict[str, str], str]:
        m = method.upper()
        h = self._routes.get((m, path))
        if h is not None:
            return 200, {}, h()
        allowed = sorted({meth for (meth, p) in self._routes if p == path} | {'OPTIONS'})
        if len(allowed) == 1 and not any(p == path for (_, p) in self._routes):
            return 404, {}, 'Not Found'
        allow_hdr = ', '.join(allowed)
        if m == 'OPTIONS':
            return 204, {'Allow': allow_hdr}, ''
        return 405, {'Allow': allow_hdr}, 'Method Not Allowed'
