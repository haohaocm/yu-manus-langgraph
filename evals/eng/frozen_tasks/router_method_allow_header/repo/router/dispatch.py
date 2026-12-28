from __future__ import annotations
from typing import Callable

class Router:
    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], Callable[[], str]] = {}

    def add(self, method: str, path: str, handler: Callable[[], str]) -> None:
        self._routes[(method.upper(), path)] = handler

    def dispatch(self, method: str, path: str) -> tuple[int, dict[str, str], str]:
        h = self._routes.get((method.upper(), path))
        if h is None:
            return 404, {}, 'Not Found'
        return 200, {}, h()
