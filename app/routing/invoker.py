"""路由调用器：输入「prompt + 任务难度 + 节点名」，按档位表选模型并调用，同时记录调用统计。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage

from app.config import Settings, get_settings, resolve_model_profile
from app.routing.stats import CallRecord, CallStatsHandler, summarize_records
from app.routing.tiers import parse_difficulty, resolve_node_profile, resolve_node_tier
from app.security.privacy_filter import (
    PrivacyChannel,
    ensure_profile_allowed,
    is_local_profile,
    redact_messages,
    redact_payload,
    redact_text,
)

# 模型工厂签名：(profile, callbacks) -> 模型；默认用 app.llm.build_chat_model，单测可注入假模型
ModelFactory = Callable[[str, list[Any]], BaseChatModel]


class TierInvoker:
    """
    多模型路由调用器（一次运行一个实例）。

    - :meth:`invoke`：``invoke(messages, tier, node)`` —— 按「节点 + 任务难度」选模型并调用；
    - :meth:`model_for`：只取模型不调用，供需要 ``bind_tools`` / 流式的节点自行使用；
    - 同一「节点 + 实际档位」只建一次模型对象，所有调用记录汇总到 :attr:`records`。
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        model_factory: ModelFactory | None = None,
        records: list[CallRecord] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._factory = model_factory or self._default_factory
        self.records: list[CallRecord] = records if records is not None else []
        self._models: dict[tuple[str, str], BaseChatModel] = {}
        self._lock = threading.Lock()

    def _default_factory(self, profile: str, callbacks: list[Any]) -> BaseChatModel:
        """默认工厂：按档案名构建 ``ChatOpenAI`` 并挂上统计回调。"""
        from app.llm import build_chat_model

        return build_chat_model(self.settings, profile=profile, callbacks=callbacks)

    def route(self, tier: str, node: str) -> tuple[str, str]:
        """
        只做决策不建模型：返回 ``(实际档位, 模型档案名)``。

        例：``route("high", "summarize")`` → ``("low", "local")``（summarize 固定低档）。
        """
        task_tier = parse_difficulty(tier)
        node_tier = resolve_node_tier(node, task_tier)
        return node_tier, resolve_node_profile(node, task_tier, self.settings)

    def model_for(self, tier: str, node: str) -> BaseChatModel:
        """
        返回该节点在该任务难度下应使用的模型对象（已挂统计回调，带缓存）。

        reason 节点可在返回值上继续 ``bind_tools``，统计照常生效。
        """
        node_tier, profile = self.route(tier, node)
        # S1-T1：构建模型前强校验数据边界（纯本地模式禁止任何外部档案实例化）
        resolved_profile = ensure_profile_allowed(profile, settings=self.settings)
        key = (node, node_tier)
        with self._lock:
            model = self._models.get(key)
            if model is None:
                model_name = resolved_profile.model_name
                handler = CallStatsHandler(
                    node=node,
                    tier=node_tier,
                    profile=profile,
                    model=model_name,
                    records=self.records,
                )
                model = self._factory(profile, [handler])
                self._models[key] = model
        return model

    def invoke(
        self,
        messages: str | list[BaseMessage] | list[dict[str, Any]],
        tier: str,
        node: str,
        **kwargs: Any,
    ) -> BaseMessage:
        """
        统一调用入口：输入构造好的 prompt / 消息列表、任务难度（low/mid/high 或 easy/medium/hard）、
        当前节点名，经敏感信息脱敏后调用对应模型并返回 ``AIMessage``；本次调用自动写入 :attr:`records`。

        额外 ``kwargs`` 原样透传给模型 ``invoke``（如 ``config``）。
        """
        _, profile = self.route(tier, node)
        channel = (
            PrivacyChannel.MODEL_INPUT
            if is_local_profile(profile, settings=self.settings)
            else PrivacyChannel.OUTBOUND
        )
        sanitized: Any = messages
        if isinstance(messages, str):
            sanitized = redact_text(messages, channel=channel, settings=self.settings)
        elif isinstance(messages, list):
            if messages and all(isinstance(m, BaseMessage) for m in messages):
                sanitized = redact_messages(messages, channel=channel, settings=self.settings)
            else:
                sanitized = redact_payload(messages, channel=channel, settings=self.settings)
        return self.model_for(tier, node).invoke(sanitized, **kwargs)

    def summary(self) -> dict[str, Any]:
        """返回本次运行的调用统计汇总（总计 + 按档位）。"""
        return summarize_records(self.records)
