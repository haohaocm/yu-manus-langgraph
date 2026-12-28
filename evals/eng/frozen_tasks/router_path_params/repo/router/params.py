from __future__ import annotations
from typing import Any

def match_pattern(pattern: str, path: str) -> dict[str, Any] | None:
    p_parts = pattern.strip('/').split('/')
    s_parts = path.strip('/').split('/')
    if len(p_parts) != len(s_parts):
        return None
    params: dict[str, Any] = {}
    for pp, sp in zip(p_parts, s_parts):
        if pp.startswith('{') and pp.endswith('}'):
            params[pp[1:-1]] = sp
        elif pp != sp:
            return None
    return params
