from __future__ import annotations

class PriorityRouter:
    def __init__(self) -> None:
        self._routes: list[tuple[str, str]] = []

    def add(self, pattern: str, name: str) -> None:
        self._routes.append((pattern, name))

    def resolve(self, path: str) -> tuple[str, dict[str, str]] | None:
        for pat, name in self._routes:
            if pat == path:
                return name, {}
        return None
