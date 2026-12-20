"""CTX-8K：估算补全（tool_calls / 工具定义）、max_tokens、自动预算、裁旧工具参数、评测指标。"""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from app.config import get_settings
from app.context.token_budget import (
    effective_context_budget,
    estimate_messages_tokens,
    estimate_tools_tokens,
    trim_messages_to_budget,
)
from app.graph.nodes import _attach_context_trim_meta, _context_budget
from evals.eng.runner import extract_metrics


@tool
def write_file(path: str, content: str) -> str:
    """把 content 写入 path（测试用假工具）。"""
    return "ok"


@tool
def read_file(path: str) -> str:
    """读取 path 的内容（测试用假工具）。"""
    return ""


def _ai_write(call_id: str, body: str) -> AIMessage:
    """构造一条调用 write_file 的 AIMessage。"""
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "write_file", "args": {"path": "a.py", "content": body}, "id": call_id}
        ],
    )


# ---------- T0：估算补全 ----------


def test_estimate_counts_tool_call_args() -> None:
    """大段 tool_calls 参数必须计入估算。"""
    plain = AIMessage(content="")
    big = _ai_write("c1", "x" * 3000)
    assert estimate_messages_tokens([plain], chars_per_token=3) == 0
    assert estimate_messages_tokens([big], chars_per_token=3) >= 1000


def test_estimate_tool_call_args_chinese_not_escaped() -> None:
    """中文参数不被转义成 \\uXXXX 放大。"""
    msg = _ai_write("c1", "中" * 300)
    assert estimate_messages_tokens([msg], chars_per_token=1) < 300 + 100


def test_estimate_tools_tokens_positive_and_grows() -> None:
    """工具定义估算 > 0，工具越多越大；无工具为 0。"""
    assert estimate_tools_tokens([], chars_per_token=3) == 0
    one = estimate_tools_tokens([read_file], chars_per_token=3)
    two = estimate_tools_tokens([read_file, write_file], chars_per_token=3)
    assert one > 0
    assert two > one


def test_effective_budget_formula() -> None:
    """窗口 − 输出 − 余量 − 工具；显式预算取小；窗口 0 退回显式。"""
    kw = dict(context_window=8192, max_output_tokens=2048, safety_margin=256)
    assert effective_context_budget(**kw, tools_tokens=1000) == 8192 - 2048 - 256 - 1000
    assert effective_context_budget(**kw, tools_tokens=1000, explicit_budget=3000) == 3000
    assert effective_context_budget(**kw, tools_tokens=1000, explicit_budget=99999) == 4888
    assert effective_context_budget(
        context_window=0, max_output_tokens=2048, safety_margin=256, explicit_budget=0
    ) == 0
    # 工具定义大到吃光窗口时有下限
    assert effective_context_budget(**kw, tools_tokens=100000) == 512


def test_settings_defaults_and_max_tokens() -> None:
    """代码默认：自动预算与输出上限关闭（窗口 0、输出 0）、余量 256、系数 3；设 2048 时模型带 max_tokens。"""
    from app.config import Settings
    from app.llm import build_chat_model

    fields = Settings.model_fields
    assert fields["model_context_window"].default == 0
    assert fields["llm_max_output_tokens"].default == 0
    assert fields["context_safety_margin"].default == 256
    assert fields["context_chars_per_token"].default == 3.0
    get_settings.cache_clear()
    s = get_settings().model_copy(update={"llm_max_output_tokens": 2048})
    model = build_chat_model(s)
    assert model.extra_body == {"max_tokens": 2048}
    # 不走 max_tokens 字段：否则会被改名成 vLLM 不认的 max_completion_tokens
    assert model.max_tokens is None


def test_max_tokens_zero_means_unset() -> None:
    """llm_max_output_tokens=0 时请求体不带 max_tokens。"""
    from app.llm import build_chat_model

    get_settings.cache_clear()
    s = get_settings().model_copy(update={"llm_max_output_tokens": 0})
    assert not build_chat_model(s).extra_body


# ---------- T1：自动预算 + 裁旧工具参数 ----------


def test_context_budget_from_settings() -> None:
    """节点侧 _context_budget 按配置推导。"""
    s = SimpleNamespace(
        model_context_window=8192,
        llm_max_output_tokens=2048,
        context_safety_margin=256,
        context_token_budget=0,
    )
    assert _context_budget(s, 1500) == 8192 - 2048 - 256 - 1500
    assert _context_budget(s) == 8192 - 2048 - 256


def test_trim_long_history_fits_window() -> None:
    """约 3 万字符历史：裁后估算 + 输出 + 工具 ≤ 8192；System 与 NEXT_STEP 保留。"""
    cpt = 3.0
    tools_tokens = estimate_tools_tokens([read_file, write_file], chars_per_token=cpt)
    s = SimpleNamespace(
        model_context_window=8192,
        llm_max_output_tokens=2048,
        context_safety_margin=256,
        context_token_budget=0,
    )
    budget = _context_budget(s, tools_tokens)
    msgs: list = [SystemMessage(content="SYS" * 200), HumanMessage(content="请改代码")]
    for i in range(6):
        msgs.append(_ai_write(f"w{i}", "y" * 2500))
        msgs.append(ToolMessage(content="R" * 2500, tool_call_id=f"w{i}", name="write_file"))
    msgs.append(HumanMessage(content="NEXT_STEP_KEEP"))
    assert estimate_messages_tokens(msgs, chars_per_token=cpt) > budget

    r = trim_messages_to_budget(msgs, budget, chars_per_token=cpt)
    assert r.trimmed is True
    assert r.tokens_after <= budget
    assert r.tokens_after + tools_tokens + 2048 <= 8192
    assert r.messages[0].content == "SYS" * 200
    assert r.messages[-1].content == "NEXT_STEP_KEEP"
    assert len(r.messages) == len(msgs)


def test_trim_shrinks_old_tool_call_args_keeps_pairing() -> None:
    """工具结果清完仍超限时，旧 AIMessage 的长参数被占位；name / id / 短参数保留。"""
    msgs = [
        SystemMessage(content="sys"),
        HumanMessage(content="task"),
        _ai_write("c1", "B" * 6000),
        ToolMessage(content="ok", tool_call_id="c1", name="write_file"),
        HumanMessage(content="next"),
    ]
    before = estimate_messages_tokens(msgs, chars_per_token=3)
    r = trim_messages_to_budget(msgs, 300, chars_per_token=3)
    assert r.tokens_after < before
    assert r.tokens_after <= 300
    ai = r.messages[2]
    assert isinstance(ai, AIMessage)
    tc = ai.tool_calls[0]
    assert tc["name"] == "write_file"
    assert tc["id"] == "c1"
    assert tc["args"]["path"] == "a.py"
    assert tc["args"]["content"] == "[trimmed 6000 chars]"
    # 原消息未被修改
    assert msgs[2].tool_calls[0]["args"]["content"] == "B" * 6000


# ---------- T2：评测指标 ----------


def test_attach_meta_and_extract_metrics() -> None:
    """context_trim 元数据 + 真实 prompt_tokens → 评测指标正确。"""
    from app.context.token_budget import TrimResult

    a1 = AIMessage(
        content="",
        response_metadata={"token_usage": {"prompt_tokens": 4200}},
    )
    _attach_context_trim_meta(
        a1, TrimResult(messages=(), trimmed=True, tokens_before=6000, tokens_after=3500, budget=4000), 500
    )
    a2 = AIMessage(content="", usage_metadata={"input_tokens": 2000, "output_tokens": 10, "total_tokens": 2010})
    _attach_context_trim_meta(
        a2, TrimResult(messages=(), trimmed=False, tokens_before=1500, tokens_after=1500, budget=4000), 500
    )
    m = extract_metrics([a1, a2])
    assert m["max_prompt_tokens"] == 4200
    assert m["max_est_prompt_tokens"] == 4000
    assert m["context_trims"] == 1
    assert m["est_ratio"] == round(4200 / 4000, 3)
    assert m["input_tokens_total"] == 4200 + 2000
    assert m["output_tokens_total"] == 10


def test_extract_metrics_without_usage_is_zero() -> None:
    """假模型无 usage 时指标为 0，不报错。"""
    m = extract_metrics([AIMessage(content="hi")])
    assert m["max_prompt_tokens"] == 0
    assert m["context_trims"] == 0
    assert m["est_ratio"] == 0
