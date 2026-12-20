"""运行级路由上下文：把本次运行的调用器与任务档位放进 contextvar，供图外的工具（Explore 子 agent）取用。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

    from app.routing.invoker import TierInvoker


@dataclass(frozen=True)
class RouteContext:
    """一次运行的路由信息：调用器、任务档位、判定理由与来源（explicit / rules / default）。"""

    invoker: TierInvoker
    task_tier: str
    route_reason: tuple[str, ...] = ()
    route_source: str = ""

    def model_for(self, node: str) -> BaseChatModel:
        """按本次任务档位取某节点的模型。"""
        return self.invoker.model_for(self.task_tier, node)


_ROUTE_CTX: ContextVar[RouteContext | None] = ContextVar("manus_route_ctx", default=None)


def current_route() -> RouteContext | None:
    """返回当前运行的路由上下文；未开启路由时为 ``None``。"""
    return _ROUTE_CTX.get()


@contextmanager
def use_route(ctx: RouteContext | None) -> Iterator[None]:
    """在 ``with`` 块内设置路由上下文，退出时还原（``ctx`` 为 None 时不做任何事）。"""
    if ctx is None:
        yield
        return
    token = _ROUTE_CTX.set(ctx)
    try:
        yield
    finally:
        _ROUTE_CTX.reset(token)
