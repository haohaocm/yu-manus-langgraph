"""MULTI-AGENT-ROUTE T3：评测层分级路由、low→mid 失败升级、额度错误中止与报告汇总（离线，假 Agent）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from evals.eng import runner
from evals.eng.report import build_report, render_markdown
from evals.eng.runner import apply_reference, is_infra_error, is_quota_error, run_task
from evals.eng.tasks import load_tasks


def _records(profile: str, cost: float) -> list[dict[str, Any]]:
    """构造一条 call_records（模拟 run_manus 路由结果）。"""
    return [{"node": "reason", "profile": profile, "latency_s": 1.5, "cost_cny": cost}]


class _FakeAgent:
    """
    假 Agent：按 ``plan[difficulty]`` 决定这次是「做对（套参考答案）」「不做」还是「抛异常」，
    并记录每次收到的难度。
    """

    def __init__(self, plan: dict[str | None, str]) -> None:
        self.plan = plan
        self.calls: list[str | None] = []

    def __call__(self, task, workdir: Path, difficulty: str | None = None) -> dict[str, Any]:
        """模拟一次 run_manus。"""
        self.calls.append(difficulty)
        action = self.plan.get(difficulty, "noop")
        if action.startswith("raise:"):
            raise RuntimeError(action[len("raise:"):])
        if action == "solve":
            apply_reference(task, workdir)
        profile = "local" if difficulty in ("easy", "low") else "cloud"
        cost = 0.0 if profile == "local" else 0.01
        return {
            "status": "completed",
            "end_reason": "done",
            "answer": task.reference_answer if action == "solve" else "",
            "steps": 3,
            "messages": [],
            "call_records": _records(profile, cost),
        }


@pytest.fixture
def easy_task():
    """easy 题（路由档位 low）。"""
    return load_tasks(["bugfix_off_by_one"])[0]


@pytest.fixture
def medium_task():
    """medium 题（路由档位 mid）。"""
    return load_tasks(["fix_import_error"])[0]


def test_low_fail_escalates_to_mid_once(monkeypatch, easy_task) -> None:
    """low 档没做对 → 新工作区用 mid 重跑一次；花费 / 调用次数累加，首轮摘要保留。"""
    agent = _FakeAgent({"easy": "noop", "mid": "solve"})
    monkeypatch.setattr(runner, "_run_agent", agent)
    r = run_task(easy_task, route=True)
    assert agent.calls == ["easy", "mid"]
    assert r.passed and r.escalated
    assert r.route_tier == "mid"
    assert r.metrics["first_attempt"]["route_tier"] == "low"
    assert r.metrics["route_cost_cny"] == pytest.approx(0.01)
    assert r.metrics["route_local_calls"] == 1 and r.metrics["route_cloud_calls"] == 1
    assert isinstance(r.metrics["route_calls"], int)


def test_low_pass_does_not_escalate(monkeypatch, easy_task) -> None:
    """low 档做对了不升级，全程本地、花费 0。"""
    agent = _FakeAgent({"easy": "solve"})
    monkeypatch.setattr(runner, "_run_agent", agent)
    r = run_task(easy_task, route=True)
    assert agent.calls == ["easy"]
    assert r.passed and not r.escalated
    assert r.route_tier == "low"
    assert r.metrics["route_cost_cny"] == 0.0


def test_mid_fail_does_not_escalate(monkeypatch, medium_task) -> None:
    """mid 档失败不再升级（只做 low→mid 一次）。"""
    agent = _FakeAgent({"medium": "noop"})
    monkeypatch.setattr(runner, "_run_agent", agent)
    r = run_task(medium_task, route=True)
    assert agent.calls == ["medium"]
    assert not r.passed and not r.escalated


def test_quota_error_does_not_escalate(monkeypatch, easy_task) -> None:
    """额度耗尽属于基础设施故障：不升级，归类 infra_error。"""
    agent = _FakeAgent({"easy": "raise:PermissionDeniedError: Error code: 403 Free quota exhausted"})
    monkeypatch.setattr(runner, "_run_agent", agent)
    r = run_task(easy_task, route=True)
    assert agent.calls == ["easy"]
    assert r.failure_category == "infra_error"


def test_no_escalate_flag_and_no_route(monkeypatch, easy_task) -> None:
    """escalate=False 不升级；route=False 不传难度（旧单模型行为）。"""
    agent = _FakeAgent({"easy": "noop", None: "noop"})
    monkeypatch.setattr(runner, "_run_agent", agent)
    run_task(easy_task, route=True, escalate=False)
    run_task(easy_task, route=False)
    assert agent.calls == ["easy", None]


def test_route_metrics_counts_any_non_local_as_cloud() -> None:
    """deepseek / deepseek_pro 等非 local 档案都计入云端调用。"""
    out = {"call_records": [
        {"profile": "deepseek", "cost_cny": 0.01, "latency_s": 1},
        {"profile": "deepseek_pro", "cost_cny": 0.02, "latency_s": 1},
        {"profile": "local", "cost_cny": 0.0, "latency_s": 1},
    ]}
    m = runner.route_metrics(out)
    assert (m["route_cloud_calls"], m["route_local_calls"]) == (2, 1)


def test_quota_markers() -> None:
    """403 / 401 / 免费额度耗尽算额度错误，也算基础设施故障；普通异常不算。"""
    assert is_quota_error("openai.PermissionDeniedError: Error code: 403 - Free quota exhausted")
    assert is_quota_error("AuthenticationError: Error code: 401")
    assert is_infra_error("Error code: 403")
    assert not is_quota_error("ValueError: boom")


def test_report_routing_section(monkeypatch, easy_task, medium_task) -> None:
    """报告：按档位汇总通过、升级、花费、云端 / 本地调用，并渲染分级路由小节。"""
    monkeypatch.setattr(
        runner, "_run_agent", _FakeAgent({"easy": "noop", "mid": "solve", "medium": "solve"})
    )
    runs = [run_task(easy_task, route=True), run_task(medium_task, route=True)]
    rep = build_report(runs, mode="live_route", repeat=1, model="qwen4-35b-a3b", llm_profile="route")
    s = rep["summary"]
    assert s["routing"] is True
    assert s["escalated_runs"] == 1
    assert s["by_route_tier"]["mid"]["runs"] == 2
    assert s["by_route_tier"]["mid"]["passed"] == 2
    assert s["route_cost_cny"] == pytest.approx(0.02)
    md = render_markdown(rep)
    assert "分级路由" in md and "| mid | 2/2 | 1 |" in md


def test_report_without_routing_unchanged(monkeypatch, easy_task) -> None:
    """非路由运行：summary 不含路由字段，Markdown 无分级路由小节。"""
    monkeypatch.setattr(runner, "_run_agent", _FakeAgent({None: "noop"}))
    rep = build_report([run_task(easy_task)], mode="live", repeat=1)
    assert "routing" not in rep["summary"]
    assert "分级路由" not in render_markdown(rep)
