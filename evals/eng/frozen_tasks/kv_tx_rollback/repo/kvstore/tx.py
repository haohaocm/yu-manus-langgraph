from __future__ import annotations
from typing import Any

class ConflictError(RuntimeError):
    pass

class Transaction:
    def __init__(self, db: 'TransactionalKV') -> None:
        self._db = db

    def __enter__(self) -> 'Transaction':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.commit()

    def get(self, key: str, default: Any = None) -> Any:
        return self._db._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._db._data[key] = value

    def delete(self, key: str) -> None:
        self._db._data.pop(key, None)

    def rollback(self) -> None:
        pass

    def commit(self) -> None:
        pass

class TransactionalKV:
    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._versions: dict[str, int] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def begin(self) -> Transaction:
        return Transaction(self)
