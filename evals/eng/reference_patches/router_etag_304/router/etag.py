from __future__ import annotations
import hashlib

def _strip_weak(tag: str) -> str:
    t = tag.strip()
    return t[2:].strip() if t.startswith('W/') else t

def serve_with_etag(body: bytes, if_none_match: str | None = None) -> tuple[int, dict[str, str], bytes]:
    etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    if if_none_match:
        candidates = [c.strip() for c in if_none_match.split(',') if c.strip()]
        if '*' in candidates or any(_strip_weak(c) == etag for c in candidates):
            return 304, {'ETag': etag}, b''
    return 200, {'ETag': etag}, body
