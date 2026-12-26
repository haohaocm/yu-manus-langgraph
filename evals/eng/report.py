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

from evals.eng.runner import TaskRun

_REPO_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = _REPO_ROOT / "artifacts" / "eval_eng"


def summarize(runs: list[TaskRun]) -> dict[str, Any]:
    """
    汇总多次尝试：

    - run 级：总次数、通过次数、通过率
    - 题级：每题尝试数、通过数、pass@k（k 次里至少过一次）
    - 平均步数/工具调用（仅统计有指标的 live 运行）、按难度与失败归类计数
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

    by_diff: dict[str, dict[str, int]] = defaultdict(lambda: {"tasks": 0, "pass_at_k": 0})
    for t in per_task.values():
        by_diff[t["difficulty"]]["tasks"] += 1
        by_diff[t["difficulty"]]["pass_at_k"] += int(t["pass_at_k"])

    steps = [r.metrics["steps"] for r in runs if "steps" in r.metrics]
    calls = [r.metrics["tool_calls_total"] for r in runs if "tool_calls_total" in r.metrics]
    total = len(runs)
    passed = sum(int(r.passed) for r in runs)
    tasks_total = len(per_task)
    tasks_pass = sum(int(t["pass_at_k"]) for t in per_task.values())
    return {
        "runs_total": total,
        "runs_passed": passed,
        "run_pass_rate": round(passed / total, 3) if total else 0.0,
        "tasks_total": tasks_total,
        "tasks_pass_at_k": tasks_pass,
        "task_pass_rate": round(tasks_pass / tasks_total, 3) if tasks_total else 0.0,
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


def build_report(
    runs: list[TaskRun],
    *,
    mode: str,
    repeat: int,
    model: str = "",
    llm_profile: str = "",
) -> dict[str, Any]:
    """组装完整报告字典（尚未落盘、尚未对比）；记录本次使用的模型、档案名与估算花费。"""
    from evals.eng.pricing import estimate_cost_cny

    summary = summarize(runs)
    summary["cost_cny"] = estimate_cost_cny(
        model=model,
        llm_profile=llm_profile,
        input_tokens=int(summary.get("input_tokens_total") or 0),
        cached_input_tokens=int(summary.get("cached_input_tokens_total") or 0),
        output_tokens=int(summary.get("output_tokens_total") or 0),
    )
    return {
        "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "repeat": repeat,
        "llm_profile": llm_profile,
        "model": model,
        "summary": summary,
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


def render_markdown(report: dict[str, Any]) -> str:
    """把报告渲染成便于人读的 Markdown 摘要。"""
    s = report["summary"]
    lines = [
        f"# EVAL-ENG 报告 {report['run_at']}",
        "",
        f"- 模式：`{report['mode']}`，档案：`{report.get('llm_profile') or '-'}`，"
        f"每题 {report['repeat']} 次，模型：`{report.get('model') or '-'}`",
        f"- 题级通过（pass@{report['repeat']}）：**{s['tasks_pass_at_k']}/{s['tasks_total']}**"
        f"（{s['task_pass_rate']:.0%}）",
        f"- 单次通过：{s['runs_passed']}/{s['runs_total']}（{s['run_pass_rate']:.0%}）",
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
