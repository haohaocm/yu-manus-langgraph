"""
INT-1 V0：可选 ingress（入站）共享密钥校验。

仅当 Settings.ingress_api_key 非空时，拦截 ``/agent/*``；
``/health``、静态页、文档等不受影响，便于本地试玩。
"""

from __future__ import annotations

from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.config import get_settings

_HEADER_KEY = "x-manus-key"
_AUTH_PREFIX = "bearer "


def extract_ingress_key(request: Request) -> str:
    """从 ``X-Manus-Key`` 或 ``Authorization: Bearer`` 取出调用方密钥（无则空串）。"""
    raw = (request.headers.get(_HEADER_KEY) or "").strip()
    if raw:
        return raw
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith(_AUTH_PREFIX):
        return auth[len(_AUTH_PREFIX) :].strip()
    return ""


def path_requires_ingress_key(path: str) -> bool:
    """是否属于需密钥保护的 Agent / 附件 API 前缀。"""
    p = path or ""
    return (
        p == "/agent"
        or p.startswith("/agent/")
        or p == "/attachments"
        or p.startswith("/attachments/")
    )


class IngressApiKeyMiddleware(BaseHTTPMiddleware):
    """
    空密钥 = 关闭校验；非空则 ``/agent/*`` 必须带头且匹配。
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        settings = get_settings()
        expected = (settings.ingress_api_key or "").strip()
        if not expected:
            return await call_next(request)
        if not path_requires_ingress_key(request.url.path):
            return await call_next(request)
        provided = extract_ingress_key(request)
        if provided != expected:
            return JSONResponse(
                status_code=401,
                content={
                    "ok": False,
                    "error": "unauthorized",
                    "hint": "Set header X-Manus-Key or Authorization: Bearer <INGRESS_API_KEY>",
                },
            )
        return await call_next(request)


def install_ingress_api_key_middleware(app: FastAPI) -> None:
    """把可选 API Key 中间件挂到 FastAPI 应用上。"""
    app.add_middleware(IngressApiKeyMiddleware)
