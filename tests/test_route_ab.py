"""S5-T2 ROUTE-AB 验收：15题×4臂×3次=180条完整记录、3题估价阻断、首次/最终成功率不混算、P95与归因。"""

from __future__ import annotations

from evals.eng.route_ab import (
    ARMS,
    ArmRunRecord,
    ExperimentConfig,
    render_route_ab_markdown,
    run_route_ab_experiment,
)
from evals.eng.tasks import load_tasks


def _task_dicts() -> list[dict[str, str]]:
    """从 S5-T0 的 15 道冻结工程题抽取元数据字典。"""
    return [
        {"id": t.id, "category": t.category, "difficulty": t.difficulty}
        for t in load_tasks(suite="frozen")
    ]


def _sim_executor(task: dict[str, str], arm: str, repeat: int, cfg: ExperimentConfig) -> ArmRunRecord:
    """确定性离线模拟器：构造四臂在成本、GPU秒、首次与最终成功率上的典型差异。"""
    diff = task["difficulty"]
    if arm == "fixed_local":
        passed = diff == "easy"
        return ArmRunRecord(
            task_id=task["id"],
            category=task["category"],
            difficulty=diff,
            arm=arm,
            repeat=repeat,
            status="executed",
            first_passed=passed,
            final_passed=passed,
            internal_retries=0,
            cost_cny=0.0,
            gpu_seconds=12.0 if diff == "easy" else 28.0,
            latency_s=13.0 if diff == "easy" else 30.0,
            model_version=cfg.arm_models[arm],
        )
    if arm == "fixed_cloud":
        passed = True
        return ArmRunRecord(
            task_id=task["id"],
            category=task["category"],
            difficulty=diff,
            arm=arm,
            repeat=repeat,
            status="executed",
            first_passed=passed,
            final_passed=passed,
            internal_retries=0,
            cost_cny=0.06,
            gpu_seconds=0.0,
            latency_s=6.0 + repeat,
            model_version=cfg.arm_models[arm],
        )
    if arm == "auto_route":
        # easy 本地一次过；medium 本地首次失败后升档过（首次 False / 最终 True，明确分离不混算）；hard 有部分失败
        if diff == "easy":
            return ArmRunRecord(
                task_id=task["id"],
                category=task["category"],
                difficulty=diff,
                arm=arm,
                repeat=repeat,
                status="executed",
                first_passed=True,
                final_passed=True,
                internal_retries=0,
                cost_cny=0.0,
                gpu_seconds=11.0,
                latency_s=12.0,
                model_version=cfg.arm_models[arm],
            )
        if diff == "medium":
            return ArmRunRecord(
                task_id=task["id"],
                category=task["category"],
                difficulty=diff,
                arm=arm,
                repeat=repeat,
                status="executed",
                first_passed=False,
                final_passed=True,
                internal_retries=1,
                cost_cny=0.04,
                gpu_seconds=8.0,
                latency_s=18.0 + repeat,
                model_version=cfg.arm_models[arm],
                escalated=True,
            )
        return ArmRunRecord(
            task_id=task["id"],
            category=task["category"],
            difficulty=diff,
            arm=arm,
            repeat=repeat,
            status="executed",
            first_passed=False,
            final_passed=(repeat == 1),
            internal_retries=1,
            cost_cny=0.05,
            gpu_seconds=10.0,
            latency_s=25.0 + repeat,
            model_version=cfg.arm_models[arm],
            escalated=True,
        )
    # oracle_cap
    return ArmRunRecord(
        task_id=task["id"],
        category=task["category"],
        difficulty=diff,
        arm=arm,
        repeat=repeat,
        status="executed",
        first_passed=True,
        final_passed=True,
        internal_retries=0,
        cost_cny=0.0 if diff == "easy" else 0.05,
        gpu_seconds=10.0 if diff == "easy" else 0.0,
        latency_s=8.0,
        model_version=cfg.arm_models[arm],
    )


def test_route_ab_full_180_records_and_separated_first_vs_final_rates() -> None:
    """15 题完整批输出 180 条记录，首次/最终成功率分开统计，归因与失败复跑命令齐全。"""
    tasks = _task_dicts()
    assert len(tasks) == 15

    report = run_route_ab_experiment(
        tasks,
        _sim_executor,
        config=ExperimentConfig(suite="frozen", repeats=3, max_budget_cny=50.0),
    )
    assert report["total_records"] == 180
    assert len(report["paired_by_task"]) == 15
    for arm in ARMS:
        assert report["arms"][arm]["executed"] == 45
        assert report["arms"][arm]["missing"] == 0

    auto = report["arms"]["auto_route"]
    # 验证不混算内部重试：首次成功率严格低于最终成功率
    assert auto["first_pass_rate"] < auto["final_pass_rate"]
    assert auto["internal_retries_total"] > 0
    assert auto["p95_latency_s"] > 0

    takeaways = report["takeaways"]
    assert takeaways["saved_cost_cny_vs_fixed_cloud"] > 0
    assert takeaways["final_pass_rate_delta_vs_fixed_local"] > 0
    assert takeaways["failing_samples"]
    assert all("--production --cases" in s["rerun_cmd"] for s in takeaways["failing_samples"])

    md = render_route_ab_markdown(report)
    assert "ROUTE-AB 四臂对照实验报告" in md
    assert "`auto_route`" in md


def test_route_ab_pilot_budget_cap_emits_explicit_missing_reasons() -> None:
    """3 题试点估价超预算时立即阻断扩批，但仍补齐 180 条记录并标明缺失原因。"""
    tasks = _task_dicts()
    report = run_route_ab_experiment(
        tasks,
        _sim_executor,
        config=ExperimentConfig(suite="frozen", repeats=3, pilot_tasks=3, max_budget_cny=0.5),
    )
    assert report["pilot_estimate"]["within_budget"] is False
    assert report["total_records"] == 180
    # 试点只执行了 3 题 × 4 臂 × 1 次 = 12 条，其余 168 条显式缺失
    executed_total = sum(report["arms"][a]["executed"] for a in ARMS)
    missing_total = sum(report["arms"][a]["missing"] for a in ARMS)
    assert executed_total == 12
    assert missing_total == 168
    for arm in ARMS:
        assert "budget_cap_exceeded_at_pilot_estimate" in report["arms"][arm]["missing_reasons"]
