from __future__ import annotations
from typing import Any, Callable

def join_path(prefix: str, sub: str) -> str:
    return prefix + '/' + sub

def apply_middlewares(middlewares: list[Callable], handler: Callable) -> Callable:
    fn = handler
    for mw in middlewares:
        nxt = fn
        fn = lambda req, _mw=mw, _nxt=nxt: _mw(req, _nxt)
    return fn
