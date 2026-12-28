"""
S5-T2 ROUTE-AB：四臂对照实验引擎（fixed_local / fixed_cloud / auto_route / oracle_cap）。

特点：
1. 强制冻结同一工具集、步数预算、费用上限与代码/模型版本快照；
2. 先用 3 题试点估价（``estimate_batch_cost``），超预算自动阻止扩批并记录显式缺失原因；
3. 15 题 × 4 组 × 3 次 = 180 条记录全量显式落盘（不静默丢行）；
4. 严格分开计算首次成功率（不混算内部重试）与最终成功率、费用、GPU 秒、P95 延迟与失败样例复跑命令。
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Sequence

ARMS: tuple[str, ...] = ("fixed_local", "fixed_cloud", "auto_route", "oracle_cap")


@dataclass(frozen=True)
class ExperimentConfig:
    """四臂对照实验的统一冻结配置（保证四组同工具、同预算、同版本）。"""

    suite: str = "frozen"
    repeats: int = 3
    max_steps: int = 20
    max_budget_cny: float = 20.0
    pilot_tasks: int = 3
    tools_fingerprint: str = "default_agent_tools_v1"
    code_version: str = "working-tree"
    arm_models: dict[str, str] = field(
        default_factory=lambda: {
            "fixed_local": "Qwen2.5-32B-AWQ",
            "fixed_cloud": "deepseek-flash",
            "auto_route": "local+deepseek",
            "oracle_cap": "local+deepseek(oracle)",
        }
    )


@dataclass(frozen=True)
class ArmRunRecord:
    """单题、单臂、单次独立尝试记录（含显式缺失状态）。"""

    task_id: str
    category: str
    difficulty: str
    arm: str
    repeat: int
    status: str  # "executed" | "missing"
    missing_reason: str = ""
    first_passed: bool = False
    final_passed: bool = False
    internal_retries: int = 0
    cost_cny: float = 0.0
    gpu_seconds: float = 0.0
    latency_s: float = 0.0
    model_version: str = ""
    escalated: bool = False

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典。"""
        return asdict(self)


# 单次执行器签名：(task_meta, arm, repeat, config) -> ArmRunRecord
ArmExecutor = Callable[[dict[str, str], str, int, ExperimentConfig], ArmRunRecord]


def percentile(values: Sequence[float], pct: float) -> float:
    """计算百分位数（如 P95：``pct=95.0``），使用最近秩法，空列表返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    rank = max(1, min(len(ordered), math.ceil((pct / 100.0) * len(ordered))))
    return round(ordered[rank - 1], 3)


def estimate_batch_cost(
    pilot_records: Sequence[ArmRunRecord],
    *,
    total_tasks: int,
    repeats: int = 3,
    max_budget_cny: float = 20.0,
) -> dict[str, Any]:
    """
    依据试点样本（默认 3 题）估算整批四臂对照实验的预计费用、GPU 秒与总耗时。

    若预计总费用超过 ``max_budget_cny``，返回 ``within_budget=False`` 供调用方阻止扩批。
    """
    executed = [r for r in pilot_records if r.status == "executed"]
    pilot_task_ids = sorted({r.task_id for r in executed})
    n_pilot = len(pilot_task_ids)
    expected_full_runs = total_tasks * len(ARMS) * repeats
    if n_pilot == 0:
        return {
            "pilot_tasks": 0,
            "pilot_runs": 0,
            "pilot_cost_cny": 0.0,
            "projected_full_runs": expected_full_runs,
            "projected_cost_cny": 0.0,
            "projected_gpu_seconds": 0.0,
            "max_budget_cny": max_budget_cny,
            "within_budget": True,
        }

    # 按单题均摊乘以目标题数，再按重复次数缩放
    pilot_repeats = max(1, len(executed) / (n_pilot * len(ARMS)))
    scale = (total_tasks / n_pilot) * (repeats / pilot_repeats)
    pilot_cost = sum(r.cost_cny for r in executed)
    pilot_gpu = sum(r.gpu_seconds for r in executed)
    proj_cost = round(pilot_cost * scale, 6)
    proj_gpu = round(pilot_gpu * scale, 3)
    return {
        "pilot_tasks": n_pilot,
        "pilot_runs": len(executed),
        "pilot_cost_cny": round(pilot_cost, 6),
        "projected_full_runs": expected_full_runs,
        "projected_cost_cny": proj_cost,
        "projected_gpu_seconds": proj_gpu,
        "max_budget_cny": max_budget_cny,
        "within_budget": proj_cost <= max_budget_cny,
    }


def run_route_ab_experiment(
    tasks: Sequence[dict[str, str]],
    executor: ArmExecutor,
    *,
    config: ExperimentConfig | None = None,
) -> dict[str, Any]:
    """
    执行四臂对照实验：先跑前 ``pilot_tasks`` 题（每臂第 1 次）做预算估价；
    若估价在预算内，继续跑完全部 ``len(tasks) * 4 * repeats`` 条记录；
    若超预算或运行中累计花销触顶，其余未跑条目以 ``status="missing"`` 及明确原因补齐，
    确保输出记录总数恒等于 ``len(tasks) * 4 * repeats``。
    """
    cfg = config or ExperimentConfig()
    task_list = list(tasks)
    records: list[ArmRunRecord] = []
    spent_cny = 0.0

    # 第 1 阶段：试点估价（前 pilot_tasks 题 × 4 臂 × 第 1 次）
    pilot_slice = task_list[: min(cfg.pilot_tasks, len(task_list))]
    executed_keys: set[tuple[str, str, int]] = set()
    pilot_records: list[ArmRunRecord] = []
    for t in pilot_slice:
        for arm in ARMS:
            rec = executor(t, arm, 1, cfg)
            records.append(rec)
            pilot_records.append(rec)
            executed_keys.add((t["id"], arm, 1))
            if rec.status == "executed":
                spent_cny += rec.cost_cny

    estimate = estimate_batch_cost(
        pilot_records,
        total_tasks=len(task_list),
        repeats=cfg.repeats,
        max_budget_cny=cfg.max_budget_cny,
    )

    # 第 2 阶段：扩批或按预算止损并写入显式缺失原因
    halt_reason = "" if estimate["within_budget"] else "budget_cap_exceeded_at_pilot_estimate"
    for t in task_list:
        for arm in ARMS:
            for rep in range(1, cfg.repeats + 1):
                if (t["id"], arm, rep) in executed_keys:
                    continue
                if not halt_reason and spent_cny >= cfg.max_budget_cny:
                    halt_reason = "budget_cap_reached_during_run"
                if halt_reason:
                    records.append(
                        ArmRunRecord(
                            task_id=t["id"],
                            category=t.get("category", ""),
                            difficulty=t.get("difficulty", ""),
                            arm=arm,
                            repeat=rep,
                            status="missing",
                            missing_reason=halt_reason,
                            model_version=cfg.arm_models.get(arm, ""),
                        )
                    )
                else:
                    rec = executor(t, arm, rep, cfg)
                    records.append(rec)
                    if rec.status == "executed":
                        spent_cny += rec.cost_cny

    report = summarize_route_ab(records, config=cfg, pilot_estimate=estimate)
    return report


def summarize_route_ab(
    records: Sequence[ArmRunRecord],
    *,
    config: ExperimentConfig | None = None,
    pilot_estimate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    汇总四臂对照结果：
    - 按臂统计首次成功率（不混算内部重试）、最终成功率、总/均费用、GPU 秒、P95 延迟与缺失条数；
    - 生成逐题四臂配对表；
    - 生成收益与牺牲结论（auto_route vs fixed_cloud / fixed_local）及失败样例复跑命令清单。
    """
    cfg = config or ExperimentConfig()
    by_arm: dict[str, list[ArmRunRecord]] = {a: [] for a in ARMS}
    for r in records:
        by_arm.setdefault(r.arm, []).append(r)

    arm_summary: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        rs = by_arm.get(arm, [])
        ex = [r for r in rs if r.status == "executed"]
        miss = [r for r in rs if r.status != "executed"]
        n = len(ex)
        first_ok = sum(1 for r in ex if r.first_passed)
        final_ok = sum(1 for r in ex if r.final_passed)
        total_cost = round(sum(r.cost_cny for r in ex), 6)
        total_gpu = round(sum(r.gpu_seconds for r in ex), 3)
        latencies = [r.latency_s for r in ex]
        arm_summary[arm] = {
            "total_records": len(rs),
            "executed": n,
            "missing": len(miss),
            "missing_reasons": sorted({r.missing_reason for r in miss if r.missing_reason}),
            "first_pass_count": first_ok,
            "first_pass_rate": round(first_ok / n, 4) if n else 0.0,
            "final_pass_count": final_ok,
            "final_pass_rate": round(final_ok / n, 4) if n else 0.0,
            "internal_retries_total": sum(r.internal_retries for r in ex),
            "total_cost_cny": total_cost,
            "cost_per_success_cny": round(total_cost / final_ok, 6) if final_ok else None,
            "total_gpu_seconds": total_gpu,
            "p95_latency_s": percentile(latencies, 95.0),
        }

    # 逐题四臂配对表
    per_task_raw: dict[str, dict[str, list[ArmRunRecord]]] = defaultdict(lambda: defaultdict(list))
    task_meta: dict[str, dict[str, str]] = {}
    for r in records:
        per_task_raw[r.task_id][r.arm].append(r)
        task_meta[r.task_id] = {"category": r.category, "difficulty": r.difficulty}

    paired_by_task: list[dict[str, Any]] = []
    failing_auto_tasks: list[dict[str, Any]] = []
    failing_by_category: dict[str, int] = defaultdict(int)
    for tid in sorted(per_task_raw):
        row: dict[str, Any] = {
            "task_id": tid,
            "category": task_meta[tid]["category"],
            "difficulty": task_meta[tid]["difficulty"],
            "arms": {},
        }
        for arm in ARMS:
            ex = [r for r in per_task_raw[tid].get(arm, []) if r.status == "executed"]
            n = len(ex)
            row["arms"][arm] = {
                "executed": n,
                "first_pass_rate": round(sum(1 for r in ex if r.first_passed) / n, 4) if n else 0.0,
                "final_pass_rate": round(sum(1 for r in ex if r.final_passed) / n, 4) if n else 0.0,
                "cost_cny": round(sum(r.cost_cny for r in ex), 6),
                "gpu_seconds": round(sum(r.gpu_seconds for r in ex), 3),
                "p95_latency_s": percentile([r.latency_s for r in ex], 95.0),
            }
        paired_by_task.append(row)

        auto_stat = row["arms"]["auto_route"]
        if auto_stat["executed"] > 0 and auto_stat["final_pass_rate"] < 1.0:
            failing_by_category[row["category"] or "unknown"] += 1
            failing_auto_tasks.append(
                {
                    "task_id": tid,
                    "category": row["category"],
                    "difficulty": row["difficulty"],
                    "auto_final_pass_rate": auto_stat["final_pass_rate"],
                    "rerun_cmd": f"python -m evals.eng.run_eng --suite {cfg.suite} --production --cases {tid}",
                }
            )

    cloud = arm_summary["fixed_cloud"]
    auto = arm_summary["auto_route"]
    local = arm_summary["fixed_local"]
    saved_cny = round(cloud["total_cost_cny"] - auto["total_cost_cny"], 6)
    saved_ratio = (
        round(saved_cny / cloud["total_cost_cny"], 4) if cloud["total_cost_cny"] > 0 else 0.0
    )
    quality_delta_vs_cloud = round(auto["final_pass_rate"] - cloud["final_pass_rate"], 4)
    quality_delta_vs_local = round(auto["final_pass_rate"] - local["final_pass_rate"], 4)

    takeaways = {
        "saved_cost_cny_vs_fixed_cloud": saved_cny,
        "saved_cost_ratio_vs_fixed_cloud": saved_ratio,
        "final_pass_rate_delta_vs_fixed_cloud": quality_delta_vs_cloud,
        "final_pass_rate_delta_vs_fixed_local": quality_delta_vs_local,
        "extra_gpu_seconds_vs_fixed_cloud": round(
            auto["total_gpu_seconds"] - cloud["total_gpu_seconds"], 3
        ),
        "failing_categories": dict(sorted(failing_by_category.items())),
        "failing_samples": failing_auto_tasks,
    }

    return {
        "config": asdict(cfg),
        "pilot_estimate": pilot_estimate,
        "total_records": len(records),
        "arms": arm_summary,
        "paired_by_task": paired_by_task,
        "takeaways": takeaways,
        "records": [r.to_dict() for r in records],
    }


def render_route_ab_markdown(report: dict[str, Any]) -> str:
    """将四臂对照实验报告渲染为中文 Markdown 摘要表。"""
    lines = [
        "# ROUTE-AB 四臂对照实验报告",
        "",
        f"- 总记录数：`{report['total_records']}`（套件：`{report['config']['suite']}`，每题重复 `{report['config']['repeats']}` 次）",
        "",
        "| 实验臂 | 已执行 / 缺失 | 首次成功率 | 最终成功率 | 费用（元） | GPU 秒 | P95 延迟（秒） |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ARMS:
        s = report["arms"][arm]
        lines.append(
            f"| `{arm}` | {s['executed']} / {s['missing']} | {s['first_pass_rate']:.1%} | "
            f"{s['final_pass_rate']:.1%} | ¥{s['total_cost_cny']:.4f} | "
            f"{s['total_gpu_seconds']:.1f} | {s['p95_latency_s']:.2f} |"
        )
    t = report["takeaways"]
    lines.extend(
        [
            "",
            "## 自动路由归因",
            f"- 相比 `fixed_cloud` 节省费用：`¥{t['saved_cost_cny_vs_fixed_cloud']:.4f}`（`{t['saved_cost_ratio_vs_fixed_cloud']:.1%}`）",
            f"- 相比 `fixed_cloud` 最终成功率变化：`{t['final_pass_rate_delta_vs_fixed_cloud']:+.1%}`",
            f"- 相比 `fixed_local` 最终成功率提升：`{t['final_pass_rate_delta_vs_fixed_local']:+.1%}`",
            f"- 仍失败任务类别：`{t['failing_categories']}`",
        ]
    )
    return "\n".join(lines) + "\n"


__all__ = [
    "ARMS",
    "ArmExecutor",
    "ArmRunRecord",
    "ExperimentConfig",
    "estimate_batch_cost",
    "percentile",
    "render_route_ab_markdown",
    "run_route_ab_experiment",
    "summarize_route_ab",
]
