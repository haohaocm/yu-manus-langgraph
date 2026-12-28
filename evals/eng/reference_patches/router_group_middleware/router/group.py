from __future__ import annotations
from typing import Callable

def join_path(prefix: str, sub: str) -> str:
    parts = [p for p in (prefix.strip('/'), sub.strip('/')) if p]
    return '/' + '/'.join(parts)

def apply_middlewares(middlewares: list[Callable], handler: Callable) -> Callable:
    fn = handler
    for mw in reversed(middlewares):
        nxt = fn
        def wrapped(req, _mw=mw, _nxt=nxt):
            return _mw(req, _nxt)
        fn = wrapped
    return fn
