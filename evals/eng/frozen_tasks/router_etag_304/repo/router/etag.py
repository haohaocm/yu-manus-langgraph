from __future__ import annotations

def serve_with_etag(body: bytes, if_none_match: str | None = None) -> tuple[int, dict[str, str], bytes]:
    return 200, {}, body
