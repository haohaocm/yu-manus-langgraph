"""S0-T6 METRICS 统一指标验收测试：单次/pass@2/pass^2、零成功不可计算、故障拆分与逐次明细。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from evals.eng import runner
from evals.eng.report import (
    REPORT_SCHEMA_VERSION,
    build_attempt_record,
    build_report,
    load_report_compat,
    render_markdown,
    summarize,
)
from evals.eng.runner import TaskRun, apply_reference, classify_failure, classify_outcome_kind, route_metrics, run_task
from evals.eng.tasks import EngTask, load_tasks


def _make_run(
    task_id: str,
    attempt: int,
    passed: bool,
    *,
    first_passed: bool | None = None,
    status: str = "completed",
    verification: str = "verified",
    error: str = "",
    cost_cny: float = 0.01,
    gpu_seconds: float = 1.5,
    latency_s: float = 2.0,
    retries: int = 0,
    model_version: str = "Qwen2.5-32B-AWQ",
    failed_check: str = "hidden_tests",
) -> TaskRun:
    """构造单条评测运行结果，自动归类 failure_category 与 outcome_kind。"""
    checks = [{"name": failed_check, "passed": passed, "detail": ""}]
    run = TaskRun(
        task_id=task_id,
        difficulty="easy",
        category="bugfix",
        attempt=attempt,
        mode="live",
        passed=passed,
        first_passed=passed if first_passed is None else first_passed,
        status=status,
        verification=verification,
        error=error,
        model_version=model_version,
        retries=retries,
        cost_cny=cost_cny,
        gpu_seconds=gpu_seconds,
        latency_s=latency_s,
        metrics={"steps": 4, "tool_calls_total": 3, "elapsed_s": latency_s},
        grade={"passed": passed, "checks": checks, "changed_files": ["a.py"]},
    )
    run.failure_category = classify_failure(run)
    run.outcome_kind = classify_outcome_kind(run)
    return run


def test_s0t6_two_tasks_two_runs_single_pass_at_2_and_pass_all_2() -> None:
    """
    S0-T6 核心验收：两题各两跑，结果为（成功、失败）与（成功、成功）。
    单次 3/4（0.75）、两次内过 pass@2 = 2/2（1.0）、两次全过 pass^2 = 1/2（0.5）。
    """
    runs = [
        _make_run("task_a", 1, True, cost_cny=0.03, gpu_seconds=2.0, latency_s=3.0),
        _make_run("task_a", 2, False, cost_cny=0.03, gpu_seconds=2.5, latency_s=4.0),
        _make_run("task_b", 1, True, cost_cny=0.03, gpu_seconds=1.5, latency_s=2.0),
        _make_run("task_b", 2, True, cost_cny=0.03, gpu_seconds=2.0, latency_s=3.0),
    ]
    rep = build_report(runs, mode="live_production", repeat=2, model="Qwen2.5-32B-AWQ")
    s = rep["summary"]

    assert rep["schema_version"] == REPORT_SCHEMA_VERSION
    # 单次 3/4
    assert (s["runs_passed"], s["runs_total"]) == (3, 4)
    assert s["run_pass_rate"] == pytest.approx(0.75)
    # 两次内过 2/2
    assert (s["tasks_pass_at_k"], s["tasks_total"]) == (2, 2)
    assert s["task_pass_rate"] == pytest.approx(1.0)
    # 两次全过 1/2
    assert (s["tasks_pass_all_k"], s["tasks_total"]) == (1, 2)
    assert s["task_pass_all_rate"] == pytest.approx(0.5)
    assert s["per_task"]["task_a"]["pass_at_k"] is True
    assert s["per_task"]["task_a"]["pass_all_k"] is False
    assert s["per_task"]["task_b"]["pass_at_k"] is True
    assert s["per_task"]["task_b"]["pass_all_k"] is True

    # 成本、GPU 秒、延迟与单位成功成本
    assert s["total_cost_cny"] == pytest.approx(0.12)
    assert s["cost_per_success_cny"] == pytest.approx(0.04)
    assert s["cost_per_success_display"] == "¥0.0400"
    assert s["total_gpu_seconds"] == pytest.approx(8.0)
    assert s["avg_latency_s"] == pytest.approx(3.0)

    md = render_markdown(rep)
    assert "pass@2" in md and "2/2" in md
    assert "pass^2" in md and "1/2" in md
    assert "3/4" in md
    assert "¥0.0400" in md
    assert "## 逐次明细（METRICS）" in md


def test_s0t6_zero_success_cost_per_success_shows_not_computable() -> None:
    """S0-T6 必测项：零成功时单位成功成本为 None 且展示「不可计算」，不得除零或显示 ¥0。"""
    runs = [
        _make_run("task_a", 1, False, cost_cny=0.05, gpu_seconds=1.0, latency_s=2.0),
        _make_run("task_a", 2, False, cost_cny=0.05, gpu_seconds=1.2, latency_s=2.4),
    ]
    rep = build_report(runs, mode="live_production", repeat=2, model="deepseek-chat")
    s = rep["summary"]
    assert s["runs_passed"] == 0
    assert s["total_cost_cny"] == pytest.approx(0.10)
    assert s["cost_per_success_cny"] is None
    assert s["cost_per_success_display"] == "不可计算"

    md = render_markdown(rep)
    assert "单位成功成本 **不可计算**" in md


def test_s0t6_distinguishes_infra_failure_from_task_failure() -> None:
    """明确区分基础设施故障（连不上/额度耗尽）与任务失败，并单列有效运行通过率。"""
    r_ok = _make_run("t1", 1, True)
    r_infra = _make_run(
        "t2",
        1,
        False,
        status="error",
        verification="failed",
        error="APIConnectionError: tunnel down",
    )
    r_quota = _make_run(
        "t3",
        1,
        False,
        status="error",
        verification="failed",
        error="PermissionDeniedError: Error code: 403 Free quota exhausted",
    )
    r_task_fail = _make_run("t4", 1, False, status="completed", verification="failed")

    s = summarize([r_ok, r_infra, r_quota, r_task_fail])
    assert r_ok.outcome_kind == "passed"
    assert r_infra.outcome_kind == "infra_failure"
    assert r_quota.outcome_kind == "infra_failure"
    assert r_task_fail.outcome_kind == "task_failure"

    assert s["infra_failure_runs"] == 2
    assert s["task_failure_runs"] == 1
    assert s["valid_runs_total"] == 2
    assert s["valid_run_pass_rate"] == pytest.approx(0.5)


def test_s0t6_attempt_records_contain_all_required_fields_and_first_vs_final(monkeypatch) -> None:
    """逐次记录包含全部必需字段；oracle 升级重跑保留首次失败与最终通过。"""
    easy_task = load_tasks(["bugfix_off_by_one"])[0]

    def fake_oracle(task: EngTask, workdir: Path, difficulty: str | None = None) -> dict[str, Any]:
        if difficulty == "mid":
            apply_reference(task, workdir)
        is_local = difficulty == "easy"
        return {
            "status": "completed",
            "end_reason": "done",
            "verification": "verified" if difficulty == "mid" else "failed",
            "verification_reason": "ok" if difficulty == "mid" else "test failed",
            "answer": task.reference_answer if difficulty == "mid" else "",
            "steps": 3,
            "messages": [],
            "call_records": [
                {
                    "node": "reason",
                    "profile": "local" if is_local else "deepseek",
                    "model": "/home/data/Qwen2.5-32B-AWQ" if is_local else "deepseek-chat",
                    "latency_s": 2.4 if is_local else 1.1,
                    "cost_cny": 0.0 if is_local else 0.015,
                }
            ],
        }

    monkeypatch.setattr(runner, "_run_agent", fake_oracle)
    r = run_task(easy_task, route=True, escalate=True, attempt=2)
    try:
        rep = build_report([r], mode="live_route", repeat=2)
        assert len(rep["attempt_records"]) == 1
        rec = rep["attempt_records"][0]

        required_keys = {
            "task_id",
            "attempt",
            "first_passed",
            "final_passed",
            "model_version",
            "retries",
            "cost_cny",
            "gpu_seconds",
            "latency_s",
            "status",
            "verification",
            "hidden_grade_passed",
            "outcome_kind",
        }
        assert required_keys <= set(rec.keys())
        assert rec["task_id"] == easy_task.id
        assert rec["attempt"] == 2
        assert rec["first_passed"] is False
        assert rec["final_passed"] is True
        assert rec["retries"] == 1
        assert rec["model_version"] == "Qwen2.5-32B-AWQ+deepseek-chat"
        assert rec["cost_cny"] == pytest.approx(0.015)
        assert rec["gpu_seconds"] == pytest.approx(2.4)
        assert rec["status"] == "completed"
        assert rec["verification"] == "verified"
        assert rec["hidden_grade_passed"] is True
        assert rec["outcome_kind"] == "passed"

        # 首次通过与最终通过分开统计
        assert rep["summary"]["first_runs_passed"] == 0
        assert rep["summary"]["runs_passed"] == 1
        assert rep["summary"]["total_retries"] == 1
    finally:
        shutil.rmtree(r.workdir, ignore_errors=True)


def test_s0t6_route_metrics_counts_only_local_gpu_seconds() -> None:
    """GPU 秒仅累加本地档案（local）的纯推理耗时，云端不计本地 GPU 秒，并提取去重模型版本。"""
    out = {
        "call_records": [
            {"profile": "local", "model": "/models/Qwen2.5-32B-AWQ", "latency_s": 1.25, "cost_cny": 0.0},
            {"profile": "deepseek", "model": "deepseek-chat", "latency_s": 3.5, "cost_cny": 0.02},
            {"profile": "local", "model": "/models/Qwen2.5-32B-AWQ", "latency_s": 0.75, "cost_cny": 0.0},
        ]
    }
    m = route_metrics(out)
    assert m["route_gpu_seconds"] == pytest.approx(2.0)
    assert m["route_models"] == ["Qwen2.5-32B-AWQ", "deepseek-chat"]


def test_s0t6_status_verification_and_hidden_grade_independently_queryable() -> None:
    """S0 阶段验收：完成状态（status）、实际验证（verification）、隐藏评分（hidden_grade_passed）三者可分别查询。"""
    # 场景 1：正常完成 + 运行期测试已验证，但隐藏评分未过
    r1 = _make_run("t_hidden_miss", 1, False, status="completed", verification="verified")
    # 场景 2：正常完成 + 无测试仓库（未验证），但隐藏评分过了
    r2 = _make_run("t_unverified_hit", 1, True, status="completed", verification="unverified")

    rec1 = build_attempt_record(r1)
    rec2 = build_attempt_record(r2)
    assert (rec1["status"], rec1["verification"], rec1["hidden_grade_passed"]) == (
        "completed",
        "verified",
        False,
    )
    assert (rec2["status"], rec2["verification"], rec2["hidden_grade_passed"]) == (
        "completed",
        "unverified",
        True,
    )


def test_s0t6_legacy_v1_report_compat_parsing(tmp_path: Path) -> None:
    """旧版无 schema_version / pass^k / cost_per_success_display 的 v1 报告可平滑读取与渲染。"""
    v1_report = {
        "run_at": "2026-12-23 10:00:00",
        "mode": "live",
        "repeat": 2,
        "model": "Qwen2.5-32B-AWQ",
        "summary": {
            "runs_total": 2,
            "runs_passed": 0,
            "run_pass_rate": 0.0,
            "tasks_total": 1,
            "tasks_pass_at_k": 0,
            "task_pass_rate": 0.0,
            "avg_steps": 5.0,
            "avg_tool_calls": 4.0,
            "failure_counts": {"tests_failed": 2},
            "per_task": {
                "t1": {"difficulty": "easy", "category": "bugfix", "attempts": 2, "passes": 0, "pass_at_k": False}
            },
        },
        "results": [],
    }
    p = tmp_path / "legacy_v1.json"
    import json

    p.write_text(json.dumps(v1_report, ensure_ascii=False), encoding="utf-8")
    loaded = load_report_compat(p)
    assert loaded["schema_version"] == 1
    assert loaded["summary"]["tasks_pass_all_k"] == 0
    assert loaded["summary"]["cost_per_success_cny"] is None
    assert loaded["summary"]["cost_per_success_display"] == "不可计算"
    md = render_markdown(loaded)
    assert "不可计算" in md and "schema v1" in md
