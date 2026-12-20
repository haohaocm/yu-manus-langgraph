"""CLOUD-QWEN：百炼思考开关（extra_body）与 Responses API 封装（离线，假 client）。"""

from __future__ import annotations

from types import SimpleNamespace

from app.config import Settings, get_settings
from app.llm import build_chat_model, build_extra_body, invoke_responses, stream_chat


def _settings(**update) -> Settings:
    """基于当前配置复制一份并覆盖指定字段（不改全局缓存）。"""
    get_settings.cache_clear()
    return get_settings().model_copy(update=update)


# ---------- T0：Chat Completions 思考开关 ----------


def test_code_defaults_point_to_bailian() -> None:
    """代码默认值：百炼业务空间 + qwen4-35b-a3b，思考开关默认不传。"""
    f = Settings.model_fields
    assert "maas.aliyuncs.com/compatible-mode/v1" in f["openai_base_url"].default
    assert f["model_name"].default == "qwen4-35b-a3b"
    assert f["llm_enable_thinking"].default is None


def test_extra_body_thinking_none_not_sent() -> None:
    """思考开关为 None 且无输出上限时不带 extra_body（兼容 vLLM）。"""
    s = _settings(llm_enable_thinking=None, llm_max_output_tokens=0)
    assert build_extra_body(s) is None
    assert not build_chat_model(s).extra_body


def test_extra_body_thinking_true_false() -> None:
    """True / False 都显式写入 enable_thinking。"""
    on = _settings(llm_enable_thinking=True, llm_max_output_tokens=0)
    off = _settings(llm_enable_thinking=False, llm_max_output_tokens=0)
    assert build_chat_model(on).extra_body == {"enable_thinking": True}
    assert build_chat_model(off).extra_body == {"enable_thinking": False}


def test_extra_body_merges_with_max_tokens() -> None:
    """思考开关与 max_tokens 同时设置时互不覆盖。"""
    s = _settings(llm_enable_thinking=False, llm_max_output_tokens=1024)
    assert build_extra_body(s) == {"max_tokens": 1024, "enable_thinking": False}


# ---------- T1：Responses API ----------


class _FakeResponses:
    """记录 create 参数并返回仿百炼结构的响应。"""

    def __init__(self) -> None:
        self.kwargs: dict = {}

    def create(self, **kwargs):  # noqa: ANN003
        self.kwargs = kwargs
        return SimpleNamespace(
            output=[
                SimpleNamespace(
                    type="reasoning",
                    summary=[SimpleNamespace(text="比较小数位"), SimpleNamespace(text="9.90>9.11")],
                ),
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(text="9.9 更大。")],
                ),
            ],
            usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 12, "output_tokens": 30}),
        )


def test_invoke_responses_parses_reasoning_and_answer() -> None:
    """reasoning 摘要与 message 文本被正确解析，用量透出。"""
    fake = SimpleNamespace(responses=_FakeResponses())
    r = invoke_responses("9.9和9.11哪个大？", settings=_settings(), client=fake)
    assert r.answer == "9.9 更大。"
    assert r.reasoning == ["比较小数位", "9.90>9.11"]
    assert r.usage["output_tokens"] == 30


def test_invoke_responses_passes_model_and_thinking() -> None:
    """model / input 透传；enable_thinking 经 extra_body；None 时不带。"""
    s = _settings(model_name="qwen4-35b-a3b")
    fake = SimpleNamespace(responses=_FakeResponses())
    invoke_responses("hi", settings=s, client=fake, enable_thinking=True)
    assert fake.responses.kwargs == {
        "model": "qwen4-35b-a3b",
        "input": "hi",
        "extra_body": {"enable_thinking": True},
    }
    invoke_responses("hi", settings=s, client=fake, enable_thinking=None)
    assert "extra_body" not in fake.responses.kwargs


def test_invoke_responses_reasoning_falls_back_to_content() -> None:
    """百炼实测：reasoning 项 summary 为空、正文在 content，须退回 content。"""

    class _Bailian:
        def create(self, **kwargs):  # noqa: ANN003
            return SimpleNamespace(
                output=[
                    SimpleNamespace(
                        type="reasoning",
                        summary=[],
                        content=[SimpleNamespace(text="9.90 > 9.11")],
                    ),
                    SimpleNamespace(type="message", content=[SimpleNamespace(text="9.9 更大。")]),
                ]
            )

    r = invoke_responses("x", settings=_settings(), client=SimpleNamespace(responses=_Bailian()))
    assert r.reasoning == ["9.90 > 9.11"]
    assert r.answer == "9.9 更大。"


def test_stream_chat_yields_reasoning_then_answer() -> None:
    """原生流式：reasoning_content 与 content 分别产出；空 choices 跳过；思考开关透传。"""

    def _chunk(reasoning=None, content=None):  # noqa: ANN001, ANN202
        delta = SimpleNamespace(reasoning_content=reasoning, content=content)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

    captured: dict = {}

    class _Completions:
        def create(self, **kwargs):  # noqa: ANN003
            captured.update(kwargs)
            return iter(
                [_chunk(reasoning="想一想"), SimpleNamespace(choices=[]), _chunk(content="我是"), _chunk(content="千问")]
            )

    fake = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    out = list(
        stream_chat([{"role": "user", "content": "你是谁"}], settings=_settings(), client=fake)
    )
    assert out == [("reasoning", "想一想"), ("answer", "我是"), ("answer", "千问")]
    assert captured["stream"] is True
    assert captured["extra_body"] == {"enable_thinking": True}


def test_invoke_responses_tolerates_missing_fields() -> None:
    """输出项缺字段时容错为空，不抛异常。"""

    class _Empty:
        def create(self, **kwargs):  # noqa: ANN003
            return SimpleNamespace(output=[SimpleNamespace(type="message", content=None)])

    r = invoke_responses("x", settings=_settings(), client=SimpleNamespace(responses=_Empty()))
    assert r.answer == ""
    assert r.reasoning == []
    assert r.usage == {}
