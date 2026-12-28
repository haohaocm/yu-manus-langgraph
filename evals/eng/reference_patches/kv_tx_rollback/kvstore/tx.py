from __future__ import annotations
from typing import Any

_DELETED = object()

class ConflictError(RuntimeError):
    pass

class Transaction:
    def __init__(self, db: 'TransactionalKV') -> None:
        self._db = db
        self._base_versions: dict[str, int] = dict(db._versions)
        self._reads: set[str] = set()
        self._writes: dict[str, Any] = {}
        self._closed = False

    def __enter__(self) -> 'Transaction':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            self.rollback()
        elif not self._closed:
            self.commit()

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._writes:
            val = self._writes[key]
            return default if val is _DELETED else val
        self._reads.add(key)
        return self._db._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._writes[key] = value

    def delete(self, key: str) -> None:
        self._writes[key] = _DELETED

    def rollback(self) -> None:
        self._writes.clear()
        self._reads.clear()
        self._closed = True

    def commit(self) -> None:
        if self._closed:
            return
        touched = self._reads | set(self._writes.keys())
        for k in touched:
            if self._db._versions.get(k, 0) != self._base_versions.get(k, 0):
                self.rollback()
                raise ConflictError(f'write conflict on key {k}')
        for k, val in self._writes.items():
            if val is _DELETED:
                self._db._data.pop(k, None)
            else:
                self._db._data[k] = val
            self._db._versions[k] = self._db._versions.get(k, 0) + 1
        self._closed = True

class TransactionalKV:
    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._versions: dict[str, int] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def begin(self) -> Transaction:
        return Transaction(self)
