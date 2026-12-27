"""
EVAL-ENG 报告：汇总 → 写 JSON/Markdown → 与上一份同模式报告对比。
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from evals.eng.runner import TaskRun, classify_outcome_kind

_REPO_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = _REPO_ROOT / "artifacts" / "eval_eng"
REPORT_SCHEMA_VERSION = 2


def _run_cost_cny(run: TaskRun) -> float:
    """读取单次运行费用：优先 run.cost_cny，回退 metrics['route_cost_cny']。"""
    if run.cost_cny:
        return round(float(run.cost_cny), 6)
    return round(float(run.metrics.get("route_cost_cny") or 0.0), 6)


def _run_gpu_seconds(run: TaskRun) -> float:
    """读取单次运行本地 GPU 秒：优先 run.gpu_seconds，回退 metrics['route_gpu_seconds']。"""
    if run.gpu_seconds:
        return round(float(run.gpu_seconds), 3)
    return round(float(run.metrics.get("route_gpu_seconds") or 0.0), 3)


def _run_latency_s(run: TaskRun) -> float:
    """读取单次运行延迟（秒）：优先 run.latency_s，回退 metrics['elapsed_s'] 或 route_latency_s。"""
    if run.latency_s:
        return round(float(run.latency_s), 2)
    if "elapsed_s" in run.metrics:
        return round(float(run.metrics.get("elapsed_s") or 0.0), 2)
    return round(float(run.metrics.get("route_latency_s") or 0.0), 2)


def _run_retries(run: TaskRun) -> int:
    """读取单次运行重试次数：优先 run.retries，兼容旧数据 escalated=True 记 1。"""
    if run.retries:
        return int(run.retries)
    return 1 if run.escalated else 0


def _run_first_passed(run: TaskRun) -> bool:
    """读取单次运行的首次结果：优先 run.first_passed；兼容旧数据 escalated=True 时首轮为 False。"""
    if run.first_passed is not None:
        return bool(run.first_passed)
    if run.escalated:
        return False
    return bool(run.passed)


def _run_outcome_kind(run: TaskRun) -> str:
    """读取单次结局分类（passed / task_failure / infra_failure），缺失时现场推导。"""
    if run.outcome_kind in {"passed", "task_failure", "infra_failure"}:
        return run.outcome_kind
    return classify_outcome_kind(run)


def _format_cost_per_success(total_cost_cny: float, runs_passed: int) -> tuple[float | None, str]:
    """
    计算单位成功成本：``runs_passed > 0`` 返回 ``(单次成功成本, '¥X.XXXX')``；
    零成功时返回 ``(None, '不可计算')``，避免除零或误报 ¥0。
    """
    if runs_passed <= 0:
        return None, "不可计算"
    val = round(float(total_cost_cny) / runs_passed, 6)
    return val, f"¥{val:.4f}"


def build_attempt_record(run: TaskRun, *, default_model: str = "") -> dict[str, Any]:
    """
    S0-T6 METRICS：将单次 ``TaskRun`` 转为标准逐次指标记录。

    必含字段：``task_id``、``attempt``、``first_passed``、``final_passed``、``model_version``、
    ``retries``、``cost_cny``、``gpu_seconds``、``latency_s``、``status``、``verification``、
    ``hidden_grade_passed`` 与 ``outcome_kind``（区分基础设施故障与任务失败）。
    """
    model_ver = (run.model_version or "").strip()
    if not model_ver:
        models = run.metrics.get("route_models") or []
        if models:
            model_ver = "+".join(str(m) for m in models if m)
    if not model_ver:
        model_ver = default_model

    return {
        "task_id": run.task_id,
        "attempt": int(run.attempt),
        "first_passed": _run_first_passed(run),
        "final_passed": bool(run.passed),
        "model_version": model_ver,
        "retries": _run_retries(run),
        "retry_source": run.retry_source or "none",
        "cost_cny": _run_cost_cny(run),
        "gpu_seconds": _run_gpu_seconds(run),
        "latency_s": _run_latency_s(run),
        "status": run.status or "",
        "verification": run.verification or "",
        "verification_reason": run.verification_reason or "",
        "hidden_grade_passed": bool(run.grade.get("passed")) if isinstance(run.grade, dict) else bool(run.passed),
        "outcome_kind": _run_outcome_kind(run),
        "failure_category": run.failure_category or "",
        "patch_digest": run.patch_digest or "",
    }


def load_report_compat(source: dict[str, Any] | Path) -> dict[str, Any]:
    """
    按 ``schema_version`` 兼容读取旧版（v1）与新版（v2）评测报告，返回只读规范化副本。

    v1 报告缺少 ``schema_version`` / ``tasks_pass_all_k`` / ``cost_per_success_display`` 等字段时，
    按原 ``summary`` 字段安全推导补全，不修改磁盘上的历史文件。
    """
    raw = json.loads(source.read_text(encoding="utf-8")) if isinstance(source, Path) else dict(source)
    data = dict(raw)
    data.setdefault("schema_version", 1)
    summary = dict(data.get("summary") or {})
    per_task = summary.get("per_task") or {}
    if "tasks_pass_all_k" not in summary and isinstance(per_task, dict):
        pass_all = sum(
            1
            for t in per_task.values()
            if int(t.get("attempts") or 0) > 0 and int(t.get("passes") or 0) == int(t.get("attempts") or 0)
        )
        tasks_total = int(summary.get("tasks_total") or len(per_task))
        summary["tasks_pass_all_k"] = pass_all
        summary["task_pass_all_rate"] = round(pass_all / tasks_total, 3) if tasks_total else 0.0
    if "cost_per_success_display" not in summary:
        runs_passed = int(summary.get("runs_passed") or 0)
        total_cost = float(summary.get("total_cost_cny") or summary.get("route_cost_cny") or 0.0)
        val, disp = _format_cost_per_success(total_cost, runs_passed)
        summary["cost_per_success_cny"] = val
        summary["cost_per_success_display"] = disp
    data["summary"] = summary
    return data


def summarize(runs: list[TaskRun]) -> dict[str, Any]:
    """
    汇总多次尝试：

    - run 级：总次数、首次与最终通过次数、单次通过率
    - 题级：每题尝试数、通过数、``pass@k``（k 次内至少过一次）、``pass^k``（k 次全部通过）
    - 故障区分：基础设施故障（``infra_failure_runs``）与任务失败（``task_failure_runs``）
    - 成本与性能：总费用、总 GPU 秒、平均延迟、总重试、单位成功成本（零成功记不可计算）
    """
    per_task: dict[str, dict[str, Any]] = {}
    for r in runs:
        t = per_task.setdefault(
            r.task_id,
            {"difficulty": r.difficulty, "category": r.category, "attempts": 0, "passes": 0},
        )
        t["attempts"] += 1
        t["passes"] += int(r.passed)
    for t in per_task.values():
        t["pass_at_k"] = t["passes"] > 0
        t["pass_all_k"] = t["attempts"] > 0 and t["passes"] == t["attempts"]

    by_diff: dict[str, dict[str, int]] = defaultdict(
        lambda: {"tasks": 0, "pass_at_k": 0, "pass_all_k": 0}
    )
    for t in per_task.values():
        by_diff[t["difficulty"]]["tasks"] += 1
        by_diff[t["difficulty"]]["pass_at_k"] += int(t["pass_at_k"])
        by_diff[t["difficulty"]]["pass_all_k"] += int(t["pass_all_k"])

    steps = [r.metrics["steps"] for r in runs if "steps" in r.metrics]
    calls = [r.metrics["tool_calls_total"] for r in runs if "tool_calls_total" in r.metrics]
    latencies = [
        _run_latency_s(r)
        for r in runs
        if (r.latency_s or "elapsed_s" in r.metrics or "route_latency_s" in r.metrics)
    ]

    total = len(runs)
    passed = sum(int(r.passed) for r in runs)
    first_passed = sum(int(_run_first_passed(r)) for r in runs)
    tasks_total = len(per_task)
    tasks_pass = sum(int(t["pass_at_k"]) for t in per_task.values())
    tasks_pass_all = sum(int(t["pass_all_k"]) for t in per_task.values())

    outcome_counts = Counter(_run_outcome_kind(r) for r in runs)
    infra_failures = int(outcome_counts.get("infra_failure", 0))
    task_failures = int(outcome_counts.get("task_failure", 0))
    valid_runs = total - infra_failures

    total_cost = round(sum(_run_cost_cny(r) for r in runs), 6)
    total_gpu = round(sum(_run_gpu_seconds(r) for r in runs), 3)
    total_retries = sum(_run_retries(r) for r in runs)
    cps_val, cps_disp = _format_cost_per_success(total_cost, passed)

    return {
        "runs_total": total,
        "runs_passed": passed,
        "run_pass_rate": round(passed / total, 3) if total else 0.0,
        "first_runs_passed": first_passed,
        "first_run_pass_rate": round(first_passed / total, 3) if total else 0.0,
        "tasks_total": tasks_total,
        "tasks_pass_at_k": tasks_pass,
        "task_pass_rate": round(tasks_pass / tasks_total, 3) if tasks_total else 0.0,
        "tasks_pass_all_k": tasks_pass_all,
        "task_pass_all_rate": round(tasks_pass_all / tasks_total, 3) if tasks_total else 0.0,
        "infra_failure_runs": infra_failures,
        "task_failure_runs": task_failures,
        "valid_runs_total": valid_runs,
        "valid_run_pass_rate": round(passed / valid_runs, 3) if valid_runs > 0 else None,
        "total_cost_cny": total_cost,
        "total_gpu_seconds": total_gpu,
        "avg_latency_s": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "total_retries": total_retries,
        "cost_per_success_cny": cps_val,
        "cost_per_success_display": cps_disp,
        "avg_steps": round(sum(steps) / len(steps), 1) if steps else None,
        "avg_tool_calls": round(sum(calls) / len(calls), 1) if calls else None,
        "leaked_tool_call_runs": sum(1 for r in runs if r.metrics.get("leaked_tool_calls")),
        "truncated_runs": sum(1 for r in runs if r.metrics.get("truncated_outputs")),
        "syntax_rejected_total": sum(int(r.metrics.get("syntax_rejected") or 0) for r in runs),
        "defs_rejected_total": sum(int(r.metrics.get("defs_rejected") or 0) for r in runs),
        "read_before_edit_blocks_total": sum(
            int(r.metrics.get("read_before_edit_blocks") or 0) for r in runs
        ),
        "read_before_edit_blocked_runs": sum(1 for r in runs if r.metrics.get("read_before_edit_blocks")),
        "read_before_edit_stale_blocks_total": sum(
            int(r.metrics.get("read_before_edit_stale_blocks") or 0) for r in runs
        ),
        "str_replace_unescaped_total": sum(
            int(r.metrics.get("str_replace_unescaped") or 0) for r in runs
        ),
        "str_replace_unescaped_runs": sum(1 for r in runs if r.metrics.get("str_replace_unescaped")),
        "str_replace_diff_hints_total": sum(
            int(r.metrics.get("str_replace_diff_hints") or 0) for r in runs
        ),
        "str_replace_hint_recovered_total": sum(
            int(r.metrics.get("str_replace_hint_recovered") or 0) for r in runs
        ),
        "edit_gate_blocks_total": sum(int(r.metrics.get("edit_gate_blocks") or 0) for r in runs),
        "edit_gate_blocked_runs": sum(1 for r in runs if r.metrics.get("edit_gate_blocks")),
        "completion_judge_blocks_total": sum(
            int(r.metrics.get("completion_judge_blocks") or 0) for r in runs
        ),
        "max_prompt_tokens": max((int(r.metrics.get("max_prompt_tokens") or 0) for r in runs), default=0),
        "max_est_prompt_tokens": max(
            (int(r.metrics.get("max_est_prompt_tokens") or 0) for r in runs), default=0
        ),
        "context_trims_total": sum(int(r.metrics.get("context_trims") or 0) for r in runs),
        "context_trimmed_runs": sum(1 for r in runs if r.metrics.get("context_trims")),
        "max_est_ratio": max((float(r.metrics.get("est_ratio") or 0) for r in runs), default=0.0),
        "max_window_ratio": max(
            (float(r.metrics.get("max_window_ratio") or 0) for r in runs), default=0.0
        ),
        "max_tokens_steps_total": sum(int(r.metrics.get("max_tokens_steps") or 0) for r in runs),
        "input_tokens_total": sum(int(r.metrics.get("input_tokens_total") or 0) for r in runs),
        "cached_input_tokens_total": sum(
            int(r.metrics.get("cached_input_tokens_total") or 0) for r in runs
        ),
        "output_tokens_total": sum(int(r.metrics.get("output_tokens_total") or 0) for r in runs),
        "reasoning_tokens_total": sum(
            int(r.metrics.get("reasoning_tokens_total") or 0) for r in runs
        ),
        "fallback_runs": sum(
            1 for r in runs if r.metrics.get("fallback_parsed") or r.metrics.get("fallback_retries")
        ),
        "by_difficulty": dict(by_diff),
        "failure_counts": dict(Counter(r.failure_category for r in runs if r.failure_category)),
        "per_task": per_task,
        **summarize_routing(runs),
    }


def summarize_routing(runs: list[TaskRun]) -> dict[str, Any]:
    """
    MULTI-AGENT-ROUTE：按路由档位汇总运行数、通过数、实计花费、云端 / 本地调用次数与升级次数；
    没有路由运行时返回空字典（旧报告格式不变）。
    """
    routed = [r for r in runs if r.route_tier]
    if not routed:
        return {}
    by_tier: dict[str, dict[str, Any]] = {}
    for r in routed:
        t = by_tier.setdefault(
            r.route_tier,
            {"runs": 0, "passed": 0, "escalated": 0, "cost_cny": 0.0,
             "cloud_calls": 0, "local_calls": 0},
        )
        t["runs"] += 1
        t["passed"] += int(r.passed)
        t["escalated"] += int(r.escalated)
        t["cost_cny"] = round(t["cost_cny"] + float(r.metrics.get("route_cost_cny") or 0), 6)
        t["cloud_calls"] += int(r.metrics.get("route_cloud_calls") or 0)
        t["local_calls"] += int(r.metrics.get("route_local_calls") or 0)
    return {
        "routing": True,
        "route_cost_cny": round(sum(t["cost_cny"] for t in by_tier.values()), 6),
        "route_cloud_calls": sum(t["cloud_calls"] for t in by_tier.values()),
        "route_local_calls": sum(t["local_calls"] for t in by_tier.values()),
        "escalated_runs": sum(t["escalated"] for t in by_tier.values()),
        "by_route_tier": by_tier,
    }


def compare(prev: dict[str, Any] | None, cur: dict[str, Any]) -> dict[str, Any] | None:
    """
    与上一份报告对比：题级通过率变化、逐题翻转（过→挂 / 挂→过）、平均步数变化。

    只对比两份都包含的题；没有上一份时返回 None。
    """
    if not prev:
        return None
    p_tasks = prev["summary"]["per_task"]
    c_tasks = cur["summary"]["per_task"]
    common = sorted(set(p_tasks) & set(c_tasks))
    regressed = [t for t in common if p_tasks[t]["pass_at_k"] and not c_tasks[t]["pass_at_k"]]
    fixed = [t for t in common if not p_tasks[t]["pass_at_k"] and c_tasks[t]["pass_at_k"]]

    def _delta(key: str) -> float | None:
        a, b = prev["summary"].get(key), cur["summary"].get(key)
        if a is None or b is None:
            return None
        return round(b - a, 3)

    return {
        "prev_file": prev.get("_file", ""),
        "common_tasks": len(common),
        "task_pass_rate_delta": _delta("task_pass_rate"),
        "run_pass_rate_delta": _delta("run_pass_rate"),
        "avg_steps_delta": _delta("avg_steps"),
        "regressed": regressed,
        "fixed": fixed,
    }


def find_previous(mode: str, *, reports_dir: Path = REPORTS_DIR) -> dict[str, Any] | None:
    """找同模式最近一份报告（按文件名时间戳排序）；没有则返回 None。"""
    if not reports_dir.is_dir():
        return None
    files = sorted(reports_dir.glob(f"*_{mode}.json"))
    if not files:
        return None
    data = json.loads(files[-1].read_text(encoding="utf-8"))
    data["_file"] = files[-1].name
    return data


def _infer_protocol_meta(
    runs: list[TaskRun],
    *,
    mode: str,
    eval_protocol: str = "",
    difficulty_source: str = "",
    retry_source: str = "",
) -> dict[str, str]:
    """
    S0-T5 EVAL-SPLIT：汇总本批运行的评测协议、难度标签来源与重试来源。

    优先采用显式参数，否则从 ``runs`` 与 ``mode`` 自动推断，确保旧报告与旧调用兼容。
    """
    proto = (eval_protocol or "").strip()
    if not proto:
        protos = {r.eval_protocol for r in runs if getattr(r, "eval_protocol", "")}
        if "production" in protos or mode == "live_production":
            proto = "production"
        elif "oracle" in protos or mode == "live_route":
            proto = "oracle"
        elif mode in {"ref", "noop"}:
            proto = mode
        else:
            proto = "single"

    diff_src = (difficulty_source or "").strip()
    if not diff_src:
        srcs = {r.difficulty_source for r in runs if getattr(r, "difficulty_source", "")}
        if "auto" in srcs or proto == "production":
            diff_src = "auto"
        elif "oracle_task_label" in srcs or proto == "oracle":
            diff_src = "oracle_task_label"
        else:
            diff_src = "none"

    ret_src = (retry_source or "").strip()
    if not ret_src:
        rsrcs = {r.retry_source for r in runs if getattr(r, "retry_source", "")}
        if "grader_low_to_mid" in rsrcs:
            ret_src = "grader_low_to_mid"
        else:
            ret_src = "none"

    return {
        "eval_protocol": proto,
        "difficulty_source": diff_src,
        "retry_source": ret_src,
    }


def build_report(
    runs: list[TaskRun],
    *,
    mode: str,
    repeat: int,
    model: str = "",
    llm_profile: str = "",
    eval_protocol: str = "",
    difficulty_source: str = "",
    retry_source: str = "",
) -> dict[str, Any]:
    """组装完整报告字典（尚未落盘、尚未对比）；记录模型、协议、标签/重试来源与估算花费。"""
    from evals.eng.pricing import estimate_cost_cny

    meta = _infer_protocol_meta(
        runs,
        mode=mode,
        eval_protocol=eval_protocol,
        difficulty_source=difficulty_source,
        retry_source=retry_source,
    )
    summary = summarize(runs)
    est_cost = estimate_cost_cny(
        model=model,
        llm_profile=llm_profile,
        input_tokens=int(summary.get("input_tokens_total") or 0),
        cached_input_tokens=int(summary.get("cached_input_tokens_total") or 0),
        output_tokens=int(summary.get("output_tokens_total") or 0),
    )
    summary["cost_cny"] = est_cost
    # 单模型无 route_cost_cny 时用估算花费补齐 total_cost_cny 与单位成功成本
    if not summary["total_cost_cny"] and est_cost and est_cost.get("total_cny"):
        summary["total_cost_cny"] = round(float(est_cost["total_cny"]), 6)
        cps_val, cps_disp = _format_cost_per_success(
            summary["total_cost_cny"], int(summary.get("runs_passed") or 0)
        )
        summary["cost_per_success_cny"] = cps_val
        summary["cost_per_success_display"] = cps_disp

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "eval_protocol": meta["eval_protocol"],
        "difficulty_source": meta["difficulty_source"],
        "retry_source": meta["retry_source"],
        "repeat": repeat,
        "llm_profile": llm_profile,
        "model": model,
        "summary": summary,
        "attempt_records": [build_attempt_record(r, default_model=model) for r in runs],
        "results": [r.to_dict() for r in runs],
    }


def _format_cost_line(cost: dict[str, Any] | None) -> str:
    """把 cost_cny 字典渲染成 Markdown 估算花费行。"""
    if not cost:
        return "- 估算花费：-（模型未录入单价表）"
    return (
        f"- 估算花费：**¥{cost['total_cny']:.4f}**"
        f"（未命中输入 ¥{cost['uncached_input_cny']:.4f} + "
        f"缓存命中 ¥{cost['cached_input_cny']:.4f} + "
        f"输出 ¥{cost['output_cny']:.4f}；"
        f"缓存命中率 {cost['cache_hit_rate']:.1%}）"
    )


def _format_protocol_line(report: dict[str, Any]) -> str:
    """渲染 S0-T5 评测协议、难度标签来源与重试来源行，显式区分 oracle 与 production。"""
    proto = str(report.get("eval_protocol") or "").strip()
    if not proto:
        mode = str(report.get("mode") or "")
        proto = "production" if mode == "live_production" else ("oracle" if mode == "live_route" else "single")
    diff_src = str(report.get("difficulty_source") or ("auto" if proto == "production" else ("oracle_task_label" if proto == "oracle" else "none")))
    retry_src = str(report.get("retry_source") or "none")
    if proto == "oracle":
        retry_desc = (
            "grader_low_to_mid（隐藏评分驱动 low→mid 重跑，仅作对照）"
            if retry_src == "grader_low_to_mid"
            else "none（已关闭评分驱动重跑）"
        )
        return (
            f"- 评测协议：**`oracle`（已知难度对照）**；"
            f"难度标签来源：`{diff_src}`；重试来源：`{retry_desc}`"
        )
    if proto == "production":
        return (
            f"- 评测协议：**`production`（实际入口，先冻结补丁再独立评分）**；"
            f"难度标签来源：`{diff_src}`（系统自判，不读题库 difficulty）；"
            f"重试来源：`{retry_src}`（禁用评分驱动线上重试）"
        )
    return f"- 评测协议：`{proto}`；难度标签来源：`{diff_src}`；重试来源：`{retry_src}`"


def render_markdown(report: dict[str, Any]) -> str:
    """把报告渲染成便于人读的 Markdown 摘要（兼容 v1 旧报告与 v2 统一指标报告）。"""
    norm = load_report_compat(report)
    s = norm["summary"]
    k = norm["repeat"]
    pass_all = int(s.get("tasks_pass_all_k") or 0)
    pass_all_rate = float(s.get("task_pass_all_rate") or 0.0)
    cps_disp = str(s.get("cost_per_success_display") or "不可计算")
    avg_lat = s.get("avg_latency_s")
    lines = [
        f"# EVAL-ENG 报告 {norm['run_at']}",
        "",
        f"- 模式：`{norm['mode']}`，档案：`{norm.get('llm_profile') or '-'}`，"
        f"每题 {k} 次，模型：`{norm.get('model') or '-'}`（schema v{norm.get('schema_version', 1)}）",
        _format_protocol_line(norm),
        f"- 题级通过（pass@{k}，{k} 次内过）：**{s['tasks_pass_at_k']}/{s['tasks_total']}**"
        f"（{s['task_pass_rate']:.0%}）；"
        f"稳定全过（pass^{k}，{k} 次全过）：**{pass_all}/{s['tasks_total']}**"
        f"（{pass_all_rate:.0%}）",
        f"- 单次通过：{s['runs_passed']}/{s['runs_total']}（{s['run_pass_rate']:.0%}）；"
        f"故障拆分：基础设施故障 {s.get('infra_failure_runs', 0)} 次，"
        f"任务失败 {s.get('task_failure_runs', 0)} 次",
        f"- 成本与性能：总费用 ¥{float(s.get('total_cost_cny') or 0):.4f}，"
        f"单位成功成本 **{cps_disp}**，"
        f"GPU 秒 {float(s.get('total_gpu_seconds') or 0):.2f}s，"
        f"平均延迟 {f'{avg_lat}s' if avg_lat is not None else '-'}，"
        f"总重试 {s.get('total_retries', 0)} 次",
        f"- 平均步数：{s['avg_steps'] if s['avg_steps'] is not None else '-'}，"
        f"平均工具调用：{s['avg_tool_calls'] if s['avg_tool_calls'] is not None else '-'}",
        f"- tool call 泄漏成正文的运行数：{s.get('leaked_tool_call_runs', 0)}；"
        f"输出被长度截断的运行数：{s.get('truncated_runs', 0)}；"
        f"触发 tool call 兜底的运行数：{s.get('fallback_runs', 0)}",
        f"- 写入守卫拒写：语法错误 {s.get('syntax_rejected_total', 0)} 次，"
        f"覆盖删定义 {s.get('defs_rejected_total', 0)} 次，"
        f"没读就改拦截 {s.get('read_before_edit_blocks_total', 0)} 次"
        f"（{s.get('read_before_edit_blocked_runs', 0)} 次运行触发；"
        f"其中读后被改 {s.get('read_before_edit_stale_blocks_total', 0)} 次），"
        f"双转义自动修复 {s.get('str_replace_unescaped_total', 0)} 次"
        f"（{s.get('str_replace_unescaped_runs', 0)} 次运行触发），"
        f"断点提示 {s.get('str_replace_diff_hints_total', 0)} 次"
        f"（其后改成功 {s.get('str_replace_hint_recovered_total', 0)} 次）",
        f"- VERIFY-GATE 挡收尾：{s.get('edit_gate_blocks_total', 0)} 次"
        f"（{s.get('edit_gate_blocked_runs', 0)} 次运行触发）",
        f"- AI 完成裁判挡收尾：{s.get('completion_judge_blocks_total', 0)} 次",
        f"- CTX-8K：最大真实输入 {s.get('max_prompt_tokens', 0)} token"
        f"（估算最大 {s.get('max_est_prompt_tokens', 0)}，真实/估算最大比 {s.get('max_est_ratio', 0)}）；"
        f"裁剪 {s.get('context_trims_total', 0)} 步（{s.get('context_trimmed_runs', 0)} 次运行）；"
        f"窗口占用最高 {round(float(s.get('max_window_ratio', 0) or 0) * 100, 1)}%；"
        f"带动态 max_tokens {s.get('max_tokens_steps_total', 0)} 步",
        f"- token 用量（reason 步合计）：输入 {s.get('input_tokens_total', 0)}"
        f"（缓存命中 {s.get('cached_input_tokens_total', 0)}），"
        f"输出 {s.get('output_tokens_total', 0)}"
        f"（含思考 {s.get('reasoning_tokens_total', 0)}）",
        _format_cost_line(s.get("cost_cny")),
        f"- 失败归类：{s['failure_counts'] or '无'}",
        "",
    ]
    if s.get("routing"):
        lines += [
            "## 分级路由（MULTI-AGENT-ROUTE）",
            "",
            f"- 实计花费（全部节点，本地按 0 计）：**¥{s['route_cost_cny']:.4f}**；"
            f"云端调用 {s['route_cloud_calls']} 次，本地调用 {s['route_local_calls']} 次；"
            f"low→mid 升级 {s['escalated_runs']} 次",
            "- 注：上方「估算花费」按单一云端单价算 reason 步，路由模式以本节为准",
            "",
            "| 档位 | 通过/运行 | 升级 | 花费 | 云端调用 | 本地调用 |",
            "|------|-----------|------|------|----------|----------|",
        ]
        for tier in ("low", "mid", "high"):
            t = s["by_route_tier"].get(tier)
            if not t:
                continue
            lines.append(
                f"| {tier} | {t['passed']}/{t['runs']} | {t['escalated']} | "
                f"¥{t['cost_cny']:.4f} | {t['cloud_calls']} | {t['local_calls']} |"
            )
        lines.append("")
    cmp_ = report.get("compare")
    if cmp_:
        lines += [
            f"## 对比上一份（{cmp_['prev_file']}）",
            "",
            f"- 题级通过率变化：{cmp_['task_pass_rate_delta']}；平均步数变化：{cmp_['avg_steps_delta']}",
            f"- 由过变挂：{cmp_['regressed'] or '无'}",
            f"- 由挂变过：{cmp_['fixed'] or '无'}",
            "",
        ]
    lines += [
        "## 逐题",
        "",
        "| 题 | 难度 | 通过/尝试 | 失败归类 | 平均步数 |",
        "|----|------|-----------|----------|----------|",
    ]
    for tid, t in s["per_task"].items():
        rs = [r for r in report["results"] if r["task_id"] == tid]
        cats = sorted({r["failure_category"] for r in rs if r["failure_category"]})
        st = [r["metrics"]["steps"] for r in rs if "steps" in r["metrics"]]
        avg = round(sum(st) / len(st), 1) if st else "-"
        lines.append(
            f"| `{tid}` | {t['difficulty']} | {t['passes']}/{t['attempts']} | "
            f"{', '.join(cats) or '-'} | {avg} |"
        )
    attempts = norm.get("attempt_records") or []
    if attempts:
        lines += [
            "",
            "## 逐次明细（METRICS）",
            "",
            "| task_id | attempt | 首次/最终 | 模型版本 | 重试 | 费用 | GPU秒 | 延迟 | 终态 / 验证 / 结局 |",
            "|---------|---------|-----------|----------|------|------|-------|------|--------------------|",
        ]
        for rec in attempts:
            first_m = "PASS" if rec.get("first_passed") else "FAIL"
            final_m = "PASS" if rec.get("final_passed") else "FAIL"
            lines.append(
                f"| `{rec.get('task_id')}` | #{rec.get('attempt')} | {first_m}/{final_m} | "
                f"`{rec.get('model_version') or '-'}` | {rec.get('retries', 0)} | "
                f"¥{float(rec.get('cost_cny') or 0):.4f} | {float(rec.get('gpu_seconds') or 0):.2f}s | "
                f"{float(rec.get('latency_s') or 0):.2f}s | "
                f"{rec.get('status') or '-'} / {rec.get('verification') or '-'} / {rec.get('outcome_kind') or '-'} |"
            )
    return "\n".join(lines) + "\n"


def save_report(report: dict[str, Any], *, reports_dir: Path = REPORTS_DIR) -> Path:
    """先与上一份同模式报告对比，再写 ``<时间戳>_<mode>.json`` 与 ``.md``，返回 JSON 路径。"""
    reports_dir.mkdir(parents=True, exist_ok=True)
    prev = find_previous(report["mode"], reports_dir=reports_dir)
    report["compare"] = compare(prev, report)
    # 带微秒，保证同一秒内多份报告按文件名排序仍是时间顺序
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = reports_dir / f"{stamp}_{report['mode']}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    path.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")
    return path
