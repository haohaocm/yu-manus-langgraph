"""TASK-EVAL T0：缓存命中/思考 token 统计与人民币价格估算单测。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from evals.eng.pricing import estimate_cost_cny, lookup_pricing
from evals.eng.report import build_report, render_markdown
from evals.eng.runner import TaskRun, extract_metrics


def test_estimate_cost_qwen4_with_cache() -> None:
    """qwen4-35b-a3b：未命中 ¥0.4 + 缓存命中 ¥0.02 + 输出 ¥2.4 / 百万 token。"""
    c = estimate_cost_cny(
        model="qwen4-35b-a3b",
        input_tokens=1_000_000,
        cached_input_tokens=400_000,
        output_tokens=100_000,
        llm_profile="cloud",
    )
    assert c is not None
    # 60 万未命中 * 0.4 = 0.24；40 万命中 * 0.02 = 0.008；10 万输出 * 2.4 = 0.24
    assert c["uncached_input_cny"] == 0.24
    assert c["cached_input_cny"] == 0.008
    assert c["output_cny"] == 0.24
    assert c["total_cny"] == 0.488
    assert c["cache_hit_rate"] == 0.4


def test_local_profile_is_free() -> None:
    """local 档案固定 ¥0，无论模型名是否在云端单价表里。"""
    c = estimate_cost_cny(
        model="Qwen2.5-32B-AWQ",
        input_tokens=500_000,
        output_tokens=50_000,
        llm_profile="local",
    )
    assert c is not None
    assert c["total_cny"] == 0.0


def test_unknown_cloud_model_returns_none() -> None:
    """未知云端模型不报错，返回 None。"""
    assert lookup_pricing("unknown-xyz", llm_profile="cloud") is None
    assert (
        estimate_cost_cny(
            model="unknown-xyz", input_tokens=1000, output_tokens=100, llm_profile="cloud"
        )
        is None
    )


def test_extract_metrics_reads_cache_and_reasoning_tokens() -> None:
    """extract_metrics 从 usage_metadata 统计缓存命中与思考 token。"""
    a1 = AIMessage(
        content="ok",
        usage_metadata={
            "input_tokens": 1000,
            "output_tokens": 200,
            "total_tokens": 1200,
            "input_token_details": {"cache_read": 600},
            "output_token_details": {"reasoning": 150},
        },
    )
    m = extract_metrics([a1])
    assert m["input_tokens_total"] == 1000
    assert m["cached_input_tokens_total"] == 600
    assert m["output_tokens_total"] == 200
    assert m["reasoning_tokens_total"] == 150


def test_report_includes_cost_and_renders_markdown() -> None:
    """build_report 算出花费，render_markdown 展示人民币与缓存命中率。"""
    r = TaskRun(
        task_id="add_function_with_tests",
        difficulty="medium",
        category="feature",
        attempt=1,
        mode="live",
        passed=True,
        metrics={
            "steps": 5,
            "tool_calls_total": 5,
            "input_tokens_total": 100_000,
            "cached_input_tokens_total": 50_000,
            "output_tokens_total": 5_000,
            "reasoning_tokens_total": 3_000,
        },
    )
    rep = build_report([r], mode="live", repeat=1, model="qwen4-35b-a3b", llm_profile="cloud")
    cost = rep["summary"]["cost_cny"]
    assert cost is not None
    # 5万未命中*0.4=0.02 + 5万命中*0.02=0.001 + 0.5万输出*2.4=0.012 => 0.033
    assert cost["total_cny"] == 0.033
    md = render_markdown(rep)
    assert "¥0.0330" in md
    assert "缓存命中 50000" in md
    assert "含思考 3000" in md
    assert "50.0%" in md
