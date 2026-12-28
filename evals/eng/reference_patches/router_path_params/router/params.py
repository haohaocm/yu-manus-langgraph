from __future__ import annotations
from typing import Any

def match_pattern(pattern: str, path: str) -> dict[str, Any] | None:
    p_parts = [p for p in pattern.strip('/').split('/') if p]
    s_parts = [s for s in path.strip('/').split('/') if s]
    if len(p_parts) != len(s_parts):
        return None
    params: dict[str, Any] = {}
    for pp, sp in zip(p_parts, s_parts):
        if pp.startswith('{') and pp.endswith('}'):
            inner = pp[1:-1]
            if ':' in inner:
                name, typ = inner.split(':', 1)
            else:
                name, typ = inner, 'str'
            if typ == 'int':
                if not sp.isdigit():
                    return None
                params[name] = int(sp)
            else:
                params[name] = sp
        elif pp != sp:
            return None
    return params
