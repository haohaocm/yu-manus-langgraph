"""CTX-8K-DYN T0：按本步实际模型档案窗口推导预算，输出只保下限。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import SimpleChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import get_settings, resolve_model_profile
from app.context.token_budget import (
    dynamic_context_budget,
    dynamic_output_tokens,
    output_reserve_tokens,
)
from app.graph.nodes import (
    _context_budget,
    _resolve_step_profile,
    make_reason_node,
    make_summarize_node,
)
from app.tools.fs_write import str_replace, write_file
from app.tools.local_tools import terminate

_TOOLS = [write_file, str_replace, terminate]


class _CaptureModel(SimpleChatModel):
    """假模型：记录收到的消息，固定回复 done（不调工具）。"""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        object.__setattr__(self, "calls", [])
        object.__setattr__(self, "kw_calls", [])

    @property
    def _llm_type(self) -> str:
        return "capture"

    def _call(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> str:
        return "done"

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        self.calls.append(list(messages))
        self.kw_calls.append({k: v for k, v in kwargs.items() if k != "run_manager"})
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="done"))])

    def bind_tools(self, tools: list, **kwargs: Any):
        return self


def _env(monkeypatch, tmp_path, **extra: str) -> None:
    """离线环境：关 MCP / HITL / 可信度，工作区指向 tmp_path，显式预算 0。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("MCP_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CRED_SCORE_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "0")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def _state(messages: list) -> dict:
    """最小 reason 输入 state（edit 类型）。"""
    return {
        "messages": messages,
        "step": 0,
        "max_steps": 5,
        "step_logs": [],
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "rolling_summary": "",
        "summary_through_turn": -1,
        "summary_pending_rules": "",
        "summary_pending_turn_count": 0,
        "task_type": "edit",
        "query_rewrite_text": "修复 pager.py",
    }


# ---------- 纯函数 ----------


def test_output_reserve_floor_and_cap() -> None:
    """输出预留取下限；配了更小的输出上限时以上限封顶。"""
    assert output_reserve_tokens(min_output_tokens=1024) == 1024
    assert output_reserve_tokens(min_output_tokens=1024, max_output_tokens=4096) == 1024
    assert output_reserve_tokens(min_output_tokens=1024, max_output_tokens=512) == 512
    assert output_reserve_tokens(min_output_tokens=-5) == 0


def test_dynamic_budget_local_16k() -> None:
    """本地 16K：预算 = 窗口 − 工具 − 余量 − 输出下限；显式预算更大时不影响。"""
    kw = dict(context_window=16384, min_output_tokens=1024, safety_margin=256, tools_tokens=2754)
    expect = 16384 - 2754 - 256 - 1024
    assert dynamic_context_budget(**kw) == expect
    assert dynamic_context_budget(**kw, explicit_budget=24000) == expect


def test_dynamic_budget_cloud_capped_by_explicit() -> None:
    """云端 1M：由显式预算（成本帽）决定；显式 0 时为窗口推导值；窗口 0 退回显式。"""
    kw = dict(context_window=1_000_000, min_output_tokens=1024, safety_margin=256, tools_tokens=2754)
    assert dynamic_context_budget(**kw, explicit_budget=24000) == 24000
    assert dynamic_context_budget(**kw) == 1_000_000 - 2754 - 256 - 1024
    assert dynamic_context_budget(
        context_window=0, min_output_tokens=1024, safety_margin=256, explicit_budget=24000
    ) == 24000


def test_dynamic_budget_vs_old_ctx8k_gain() -> None:
    """同为 8K 窗口：动态下限比旧版固定预留 2048 多出 1024 给消息。"""
    from app.context.token_budget import effective_context_budget

    old = effective_context_budget(
        context_window=8192, max_output_tokens=2048, safety_margin=256, tools_tokens=2754
    )
    new = dynamic_context_budget(
        context_window=8192, min_output_tokens=1024, safety_margin=256, tools_tokens=2754
    )
    assert new - old == 1024


def test_dynamic_output_tokens() -> None:
    """剩余输出 = 窗口 − 估算输入 − 余量；不小于 0；窗口未知为 0。"""
    assert dynamic_output_tokens(context_window=16384, est_input_tokens=6000, safety_margin=256) == 10128
    assert dynamic_output_tokens(context_window=8192, est_input_tokens=9000, safety_margin=256) == 0
    assert dynamic_output_tokens(context_window=0, est_input_tokens=100, safety_margin=256) == 0


# ---------- 节点侧预算选择 ----------


def test_context_budget_by_profile(monkeypatch, tmp_path) -> None:
    """local 档按 16384，deepseek 档按 1M 并受显式预算约束；开关关时回到旧逻辑。"""
    _env(monkeypatch, tmp_path, CONTEXT_TOKEN_BUDGET="24000")
    s = get_settings()
    local = resolve_model_profile(s, profile="local")
    ds = resolve_model_profile(s, profile="deepseek")
    assert local.context_window == 16384
    assert ds.context_window == 1_000_000
    assert resolve_model_profile(s, profile="cloud").context_window == 1_000_000

    assert _context_budget(s, 2000, local) == 16384 - 2000 - 256 - 1024
    assert _context_budget(s, 2000, ds) == 24000

    off = s.model_copy(update={"ctx_dyn_enabled": False})
    # 旧逻辑：全局 model_context_window=0 → 显式预算
    assert _context_budget(off, 2000, local) == 24000


def test_context_budget_cloud_honors_legacy_model_context_window(monkeypatch, tmp_path) -> None:
    """旧配置 MODEL_CONTEXT_WINDOW>0 时 cloud 档案窗口以其为准（向后兼容）。"""
    _env(monkeypatch, tmp_path, MODEL_CONTEXT_WINDOW="8192")
    s = get_settings()
    cloud = resolve_model_profile(s, profile="cloud")
    assert cloud.context_window == 8192
    assert _context_budget(s, 1000, cloud) == 8192 - 1000 - 256 - 1024


def test_context_budget_without_profile_keeps_old_formula() -> None:
    """无档案（假 settings / 解析失败）走 CTX-8K 旧公式。"""
    s = SimpleNamespace(
        model_context_window=8192,
        llm_max_output_tokens=2048,
        context_safety_margin=256,
        context_token_budget=0,
        ctx_dyn_enabled=True,
    )
    assert _context_budget(s, 1500) == 8192 - 2048 - 256 - 1500


def test_resolve_step_profile_fallback(monkeypatch, tmp_path) -> None:
    """档案名为空用 llm_profile；未知档案名返回 None。"""
    _env(monkeypatch, tmp_path, LLM_PROFILE="local")
    s = get_settings()
    assert _resolve_step_profile(s, None).name == "local"
    assert _resolve_step_profile(s, "deepseek").name == "deepseek"
    assert _resolve_step_profile(s, "no_such_profile") is None


# ---------- reason / summarize 接线 ----------


def test_reason_meta_records_local_window(monkeypatch, tmp_path) -> None:
    """路由到 local：context_trim 元数据带档案名、窗口、输出下限与剩余输出空间。"""
    _env(monkeypatch, tmp_path)
    try:
        model = _CaptureModel()
        out = make_reason_node(model, _TOOLS, profile_name="local")(
            _state([HumanMessage(content="修复 pager.py")])
        )
        meta = out["messages"][-1].additional_kwargs["context_trim"]
        assert meta["profile"] == "local"
        assert meta["window"] == 16384
        assert meta["reserved_output"] == 1024
        assert meta["budget"] == 16384 - meta["tools_tokens"] - 256 - 1024
        assert meta["avail_output"] == 16384 - meta["est_prompt_tokens"] - 256
        assert meta["trimmed"] is False
    finally:
        get_settings.cache_clear()


def test_reason_trims_only_when_over_window(monkeypatch, tmp_path) -> None:
    """窗口小到放不下历史才裁剪，日志带 window / out>=；裁后估算 + 工具 + 下限 ≤ 窗口。"""
    _env(monkeypatch, tmp_path, LOCAL_CONTEXT_WINDOW="5000")
    try:
        msgs: list = [HumanMessage(content="修复 pager.py")]
        for i in range(4):
            msgs.append(
                AIMessage(
                    content="",
                    tool_calls=[{"name": "write_file", "args": {"path": f"f{i}.py", "content": "x"}, "id": f"c{i}"}],
                )
            )
            msgs.append(ToolMessage(content="R" * 3000, tool_call_id=f"c{i}", name="write_file"))
        out = make_reason_node(_CaptureModel(), _TOOLS, profile_name="local")(_state(msgs))
        meta = out["messages"][-1].additional_kwargs["context_trim"]
        assert meta["window"] == 5000
        assert meta["trimmed"] is True
        assert meta["tokens_after"] <= meta["budget"]
        assert meta["est_prompt_tokens"] + 1024 + 256 <= 5000
        assert any("context_trimmed" in l and "window=5000 out>=1024" in l for l in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_reason_same_history_not_trimmed_on_16k(monkeypatch, tmp_path) -> None:
    """同一段历史在 16K 窗口下不裁（证明只在接近窗口时才动）。"""
    _env(monkeypatch, tmp_path)
    try:
        msgs: list = [HumanMessage(content="修复 pager.py")]
        for i in range(4):
            msgs.append(
                AIMessage(
                    content="",
                    tool_calls=[{"name": "write_file", "args": {"path": f"f{i}.py", "content": "x"}, "id": f"c{i}"}],
                )
            )
            msgs.append(ToolMessage(content="R" * 3000, tool_call_id=f"c{i}", name="write_file"))
        out = make_reason_node(_CaptureModel(), _TOOLS, profile_name="local")(_state(msgs))
        meta = out["messages"][-1].additional_kwargs["context_trim"]
        assert meta["trimmed"] is False
        assert not any("context_trimmed" in l for l in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_reason_switch_off_has_no_window_meta(monkeypatch, tmp_path) -> None:
    """CTX_DYN_ENABLED=false：不写 window 字段，预算走旧逻辑（窗口 0 → 显式 0 = 不裁）。"""
    _env(monkeypatch, tmp_path, CTX_DYN_ENABLED="false")
    try:
        out = make_reason_node(_CaptureModel(), _TOOLS, profile_name="local")(
            _state([HumanMessage(content="修复 pager.py")])
        )
        meta = out["messages"][-1].additional_kwargs["context_trim"]
        assert "window" not in meta
        assert meta["budget"] == 0
    finally:
        get_settings.cache_clear()


def test_summarize_uses_profile_window(monkeypatch, tmp_path) -> None:
    """summarize 走 local 小窗口时按该窗口裁剪总结输入。"""
    _env(monkeypatch, tmp_path, LOCAL_CONTEXT_WINDOW="2500")
    try:
        msgs: list = [HumanMessage(content="修复 pager.py")]
        msgs.append(
            AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"path": "a.py", "content": "x"}, "id": "c1"}])
        )
        msgs.append(ToolMessage(content="L" * 9000, tool_call_id="c1", name="write_file"))
        state = {**_state(msgs), "status": "completed", "step_logs": ["S" * 5000]}
        out = make_summarize_node(_CaptureModel(), profile_name="local")(state)
        assert any(l.startswith("summarize : context_trimmed") for l in out["step_logs"])
    finally:
        get_settings.cache_clear()


# ---------- T1：按需带 max_tokens + 观测 ----------


def _history(n: int = 4, size: int = 3000) -> list:
    """构造 n 组「写文件调用 + 大工具结果」的本轮历史。"""
    msgs: list = [HumanMessage(content="修复 pager.py")]
    for i in range(n):
        msgs.append(
            AIMessage(
                content="",
                tool_calls=[{"name": "write_file", "args": {"path": f"f{i}.py", "content": "x"}, "id": f"c{i}"}],
            )
        )
        msgs.append(ToolMessage(content="R" * size, tool_call_id=f"c{i}", name="write_file"))
    return msgs


def test_t1_local_without_cap_sends_no_max_tokens(monkeypatch, tmp_path) -> None:
    """本地档未配输出上限：请求不带 max_tokens（交给 vLLM 按真实剩余空间），元数据 max_tokens=None。"""
    _env(monkeypatch, tmp_path)
    try:
        model = _CaptureModel()
        out = make_reason_node(model, _TOOLS, profile_name="local")(_state(_history()))
        assert "extra_body" not in model.kw_calls[0]
        assert out["messages"][-1].additional_kwargs["context_trim"]["max_tokens"] is None
    finally:
        get_settings.cache_clear()


def test_t1_local_with_cap_uses_cap_when_room(monkeypatch, tmp_path) -> None:
    """配了上限且 16K 空间充足：max_tokens = 上限。"""
    _env(monkeypatch, tmp_path, LOCAL_MAX_OUTPUT_TOKENS="4096")
    try:
        model = _CaptureModel()
        out = make_reason_node(model, _TOOLS, profile_name="local")(_state(_history()))
        assert model.kw_calls[0]["extra_body"] == {"max_tokens": 4096}
        assert out["messages"][-1].additional_kwargs["context_trim"]["max_tokens"] == 4096
    finally:
        get_settings.cache_clear()


def test_t1_cap_shrinks_to_remaining_space(monkeypatch, tmp_path) -> None:
    """小窗口 + 长历史：max_tokens 收缩到剩余空间（≥ 下限），估算输入 + max_tokens + 余量 ≤ 窗口。"""
    _env(monkeypatch, tmp_path, LOCAL_CONTEXT_WINDOW="5000", LOCAL_MAX_OUTPUT_TOKENS="4096")
    try:
        model = _CaptureModel()
        out = make_reason_node(model, _TOOLS, profile_name="local")(_state(_history()))
        meta = out["messages"][-1].additional_kwargs["context_trim"]
        sent = model.kw_calls[0]["extra_body"]["max_tokens"]
        assert sent == meta["max_tokens"]
        assert 1024 <= sent < 4096
        assert meta["est_prompt_tokens"] + sent + 256 <= 5000
    finally:
        get_settings.cache_clear()


def test_t1_keeps_thinking_field_when_overriding(monkeypatch, tmp_path) -> None:
    """DeepSeek 配了上限：按步请求体保留原思考开关字段，只覆盖 max_tokens。"""
    _env(
        monkeypatch,
        tmp_path,
        DEEPSEEK_MAX_OUTPUT_TOKENS="8000",
        DEEPSEEK_ENABLE_THINKING="false",
    )
    try:
        model = _CaptureModel()
        make_reason_node(model, _TOOLS, profile_name="deepseek")(_state(_history(1, 100)))
        assert model.kw_calls[0]["extra_body"] == {
            "max_tokens": 8000,
            "thinking": {"type": "disabled"},
        }
    finally:
        get_settings.cache_clear()


def test_t1_switch_off_sends_no_step_body(monkeypatch, tmp_path) -> None:
    """CTX_DYN_ENABLED=false：即使配了上限也不按步覆盖（沿用建模型时的静态请求体）。"""
    _env(monkeypatch, tmp_path, CTX_DYN_ENABLED="false", LOCAL_MAX_OUTPUT_TOKENS="4096")
    try:
        model = _CaptureModel()
        make_reason_node(model, _TOOLS, profile_name="local")(_state(_history(1, 100)))
        assert "extra_body" not in model.kw_calls[0]
    finally:
        get_settings.cache_clear()


def test_t1_extract_metrics_window_ratio() -> None:
    """评测指标：窗口占用取真实输入优先，max_tokens_steps 数带了上限的步。"""
    from evals.eng.runner import extract_metrics

    a1 = AIMessage(
        content="",
        response_metadata={"token_usage": {"prompt_tokens": 12288}},
        additional_kwargs={
            "context_trim": {"est_prompt_tokens": 13000, "window": 16384, "max_tokens": 2048}
        },
    )
    a2 = AIMessage(
        content="",
        additional_kwargs={"context_trim": {"est_prompt_tokens": 4000, "window": 16384, "max_tokens": None}},
    )
    a3 = AIMessage(content="", additional_kwargs={"context_trim": {"est_prompt_tokens": 9000}})
    m = extract_metrics([a1, a2, a3])
    assert m["max_window_ratio"] == round(12288 / 16384, 3)
    assert m["max_tokens_steps"] == 1
    assert extract_metrics([AIMessage(content="hi")])["max_window_ratio"] == 0