from __future__ import annotations
import hashlib
import json
from typing import Any

def _digest(items: list[dict[str, Any]]) -> str:
    blob = json.dumps(items, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(blob).hexdigest()

def dump_snapshot(entries: dict[str, tuple[Any, float | None]], now: float) -> str:
    items: list[dict[str, Any]] = []
    for k in sorted(entries):
        val, exp = entries[k]
        if exp is not None and exp <= now:
            continue
        rem = None if exp is None else round(exp - now, 6)
        items.append({'key': k, 'value': val, 'remaining_ttl': rem})
    return json.dumps({'items': items, 'checksum': _digest(items)}, sort_keys=True)

def load_snapshot(raw: str, now: float) -> dict[str, tuple[Any, float | None]]:
    payload = json.loads(raw)
    if not isinstance(payload, dict) or 'items' not in payload or 'checksum' not in payload:
        raise ValueError('invalid snapshot format')
    items = payload['items']
    if _digest(items) != payload['checksum']:
        raise ValueError('snapshot checksum mismatch')
    out: dict[str, tuple[Any, float | None]] = {}
    for item in items:
        rem = item.get('remaining_ttl')
        exp = None if rem is None else now + float(rem)
        out[str(item['key'])] = (item['value'], exp)
    return out
