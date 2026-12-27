"""大模型客户端工厂：Chat Completions（主链路 LangChain + 原生流式带思考）+ Responses API（百炼）。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from langchain_openai import ChatOpenAI

from app.config import ModelProfile, Settings, get_settings, resolve_model_profile
from app.security.privacy_filter import (
    PrivacyChannel,
    ensure_profile_allowed,
    is_local_profile,
    redact_payload,
    redact_text,
)


def _http_client(timeout: float = 120.0) -> httpx.Client:
    """``trust_env=False``：避免本机 HTTP(S)_PROXY（如 Clash :7897）劫持请求导致 502。"""
    return httpx.Client(trust_env=False, timeout=timeout)


def build_extra_body(target: Settings | ModelProfile) -> dict[str, Any] | None:
    """
    组装请求体附加字段（``extra_body``）；无字段时返回 ``None``。

    - 接受 :class:`ModelProfile` 或 :class:`Settings`（后者先按默认档案解析）。
    - ``max_output_tokens > 0``：带 ``max_tokens``（经 ``extra_body`` 传，避免 langchain_openai
      改名为实验室 vLLM 不认的 ``max_completion_tokens``）。
    - ``enable_thinking`` 非 None：按档案的 ``thinking_style`` 发思考开关——百炼发
      ``enable_thinking: bool``，DeepSeek 发 ``thinking: {"type": "enabled"|"disabled"}``；local 恒为 None 不发。
    """
    p = target if isinstance(target, ModelProfile) else resolve_model_profile(target)
    body: dict[str, Any] = {}
    max_out = int(p.max_output_tokens)
    if max_out > 0:
        body["max_tokens"] = max_out
    if p.enable_thinking is not None:
        body.update(thinking_body(p, bool(p.enable_thinking)))
    return body or None


def thinking_body(profile: ModelProfile, enabled: bool) -> dict[str, Any]:
    """按档案的 ``thinking_style`` 生成思考开关请求字段（DeepSeek 与百炼字段不同）。"""
    if profile.thinking_style == "deepseek":
        return {"thinking": {"type": "enabled" if enabled else "disabled"}}
    return {"enable_thinking": enabled}


def build_chat_model(
    settings: Settings | None = None,
    *,
    profile: str | None = None,
    callbacks: list[Any] | None = None,
) -> ChatOpenAI:
    """
    模型工厂：按档案名（``cloud`` / ``local``）创建 OpenAI 兼容 Chat Completions 客户端。

    - ``profile`` 为 ``None`` 时使用 ``settings.llm_profile``；
    - 传 ``profile="local"`` 或 ``"cloud"`` 可在同一进程内同时拿到不同模型客户端（供多模型路由）；
    - ``callbacks`` 挂在模型对象上，之后 ``bind_tools`` / 流式调用也会触发（供调用统计）；
      传了 ``callbacks`` 时同时开 ``stream_usage``，流式调用（summarize）也能拿到 token 用量。
    """
    s = settings or get_settings()
    p = ensure_profile_allowed(
        resolve_model_profile(s, profile=profile),
        settings=s,
    )
    return ChatOpenAI(
        model=p.model_name,
        api_key=p.api_key,
        base_url=p.base_url,
        temperature=0.2,
        http_client=_http_client(),
        extra_body=build_extra_body(p),
        callbacks=callbacks,
        stream_usage=bool(callbacks),
    )


def _openai_client(profile: ModelProfile) -> Any:
    """按 :class:`ModelProfile` 创建原生 ``openai.OpenAI`` 客户端（同样 ``trust_env=False``）。"""
    from openai import OpenAI

    return OpenAI(
        api_key=profile.api_key,
        base_url=profile.base_url,
        http_client=_http_client(),
    )


def stream_chat(
    messages: list[dict[str, Any]],
    *,
    enable_thinking: bool | None = True,
    settings: Settings | None = None,
    profile: str | None = None,
    client: Any = None,
) -> Iterator[tuple[str, str]]:
    """
    原生 Chat Completions 流式调用，逐块产出 ``("reasoning", 文本)`` 或 ``("answer", 文本)``。

    用于需要展示深度思考过程的场景：LangChain 的 ``ChatOpenAI`` 流式会丢弃
    ``delta.reasoning_content``，此处直接读原始 delta。支持按 ``profile`` 选模型，``client`` 可注入假对象供单测。
    """
    s = settings or get_settings()
    p = ensure_profile_allowed(
        resolve_model_profile(s, profile=profile),
        settings=s,
    )
    channel = (
        PrivacyChannel.MODEL_INPUT
        if is_local_profile(p, settings=s)
        else PrivacyChannel.OUTBOUND
    )
    safe_messages = redact_payload(messages, channel=channel, settings=s)
    client = client or _openai_client(p)
    kwargs: dict[str, Any] = {"model": p.model_name, "messages": safe_messages, "stream": True}
    if enable_thinking is not None and p.name != "local":
        kwargs["extra_body"] = thinking_body(p, bool(enable_thinking))
    for chunk in client.chat.completions.create(**kwargs):
        if not getattr(chunk, "choices", None):
            continue
        delta = chunk.choices[0].delta
        reasoning = getattr(delta, "reasoning_content", None)
        if reasoning:
            yield ("reasoning", reasoning)
        content = getattr(delta, "content", None)
        if content:
            yield ("answer", content)


@dataclass
class ResponsesResult:
    """Responses API 单次调用结果：推理摘要列表 + 最终答案 + 用量。"""

    answer: str
    reasoning: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


def _parse_responses_output(response: Any) -> ResponsesResult:
    """
    解析 ``responses.create`` 的返回：``reasoning`` 项优先取 summary 文本，
    summary 为空时退回 content（百炼实测推理正文在 content、summary 为空）；
    ``message`` 项拼接其 content 中的文本。字段缺失时容错为空。
    """
    reasoning: list[str] = []
    answer_parts: list[str] = []
    for item in getattr(response, "output", None) or []:
        kind = getattr(item, "type", "")
        if kind == "reasoning":
            parts = getattr(item, "summary", None) or getattr(item, "content", None) or []
            for part in parts:
                text = getattr(part, "text", "")
                if text:
                    reasoning.append(text)
        elif kind == "message":
            for part in getattr(item, "content", None) or []:
                text = getattr(part, "text", "")
                if text:
                    answer_parts.append(text)
    usage_obj = getattr(response, "usage", None)
    usage: dict[str, Any] = {}
    if usage_obj is not None:
        dump = getattr(usage_obj, "model_dump", None)
        usage = dump() if callable(dump) else dict(getattr(usage_obj, "__dict__", {}))
    return ResponsesResult(answer="".join(answer_parts), reasoning=reasoning, usage=usage)


def invoke_responses(
    prompt: str,
    *,
    enable_thinking: bool | None = True,
    settings: Settings | None = None,
    profile: str | None = None,
    client: Any = None,
) -> ResponsesResult:
    """
    调用百炼 Responses API（``client.responses.create``），返回推理摘要与最终答案。

    ``enable_thinking`` 非 None 时经 ``extra_body`` 传给服务端；支持按 ``profile`` 选模型，
    ``client`` 可注入假对象供单测。仅百炼等支持 Responses API 的端点可用；实验室 vLLM 不支持。
    """
    s = settings or get_settings()
    p = ensure_profile_allowed(
        resolve_model_profile(s, profile=profile),
        settings=s,
    )
    channel = (
        PrivacyChannel.MODEL_INPUT
        if is_local_profile(p, settings=s)
        else PrivacyChannel.OUTBOUND
    )
    safe_prompt = redact_text(prompt, channel=channel, settings=s)
    client = client or _openai_client(p)
    kwargs: dict[str, Any] = {"model": p.model_name, "input": safe_prompt}
    if enable_thinking is not None:
        kwargs["extra_body"] = {"enable_thinking": bool(enable_thinking)}
    return _parse_responses_output(client.responses.create(**kwargs))
