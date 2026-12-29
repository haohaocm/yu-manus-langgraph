"""
EVAL-ENG 命令行入口。

用法（在仓库根）：
  python -m evals.eng.run_eng                         # 真模型跑全部题，各 1 次
  python -m evals.eng.run_eng --repeat 2              # 每题 2 次，统计 pass@2
  python -m evals.eng.run_eng --cases a,b             # 只跑指定题
  python -m evals.eng.run_eng --dry-ref               # 离线：参考答案验判分器
  python -m evals.eng.run_eng --list                  # 列出题库
"""

from __future__ import annotations

import argparse
import sys


def _probe_qwen(profile: str | None = None, *, chat: bool = False) -> str | None:
    """
    探测模型服务（带 API Key，兼容本地隧道与百炼云端）；成功返回 None，失败返回错误文本。

    ``profile`` 为空时探测当前激活档案；``chat=True`` 额外发一次 1 token 的对话，
    能发现 ``/models`` 查不出的额度耗尽（百炼 403）。
    """
    import httpx
    from app.config import resolve_model_profile

    p = resolve_model_profile(profile=profile)
    base = str(p.base_url or "http://127.0.0.1:18000/v1").rstrip("/")
    headers = {"Authorization": f"Bearer {p.api_key}"}
    try:
        with httpx.Client(trust_env=False, timeout=30.0) as client:
            client.get(f"{base}/models", headers=headers).raise_for_status()
            if chat:
                body: dict = {
                    "model": p.model_name,
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 1,
                }
                if p.enable_thinking is not None:
                    body["enable_thinking"] = False
                resp = client.post(f"{base}/chat/completions", headers=headers, json=body)
                if resp.status_code >= 400:
                    return f"HTTP {resp.status_code}: {resp.text[:300]}"
        return None
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def route_profiles() -> list[str]:
    """当前 ``LLM_TIER_LOW/MID/HIGH`` 配置实际用到的模型档案（去重、排序），换组合只改 .env。"""
    from app.routing.tiers import TIERS, tier_to_profile

    return sorted({tier_to_profile(t) for t in TIERS})


def _probe_route_profiles() -> str | None:
    """路由模式开跑前：档位配置用到的每个档案都要能真对话；任一失败返回 ``档案: 错误``。"""
    for name in route_profiles():
        err = _probe_qwen(name, chat=True)
        if err:
            return f"{name}: {err}"
    return None


def _force_utf8_stdio() -> None:
    """把标准输出切到 UTF-8，避免 Windows CI 默认 cp1252 打印中文报告时崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    """跑题、打印逐题结果、落盘报告；返回题级未通过数（0 = 全过）。"""
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="EVAL-ENG engineering task suite")
    parser.add_argument("--cases", default="", help="逗号分隔的题目 id")
    parser.add_argument(
        "--suite",
        default="regression",
        choices=("regression", "frozen", "holdout", "all"),
        help="选择评测题集：regression(原12题默认) / frozen(S5冻结15题) / holdout(保留集) / all",
    )
    parser.add_argument("--repeat", type=int, default=1, help="每题尝试次数")
    parser.add_argument("--dry-ref", action="store_true", help="用参考答案代替 Agent")
    parser.add_argument("--list", action="store_true", help="只列出题库")
    parser.add_argument("--no-save", action="store_true", help="不落盘报告")
    parser.add_argument(
        "--route",
        action="store_true",
        help="oracle（已知难度对照）：按题库 difficulty 标签选档，默认允许隐藏评分驱动的 low→mid 重跑",
    )
    parser.add_argument(
        "--production",
        action="store_true",
        help="production（实际入口）：只收任务与可见仓库，自动判档、先冻结补丁再独立评分、禁用评分驱动重试",
    )
    parser.add_argument(
        "--no-escalate",
        action="store_true",
        help="oracle（--route）模式下关闭隐藏评分驱动的 low→mid 重跑",
    )
    args = parser.parse_args(argv)

    if args.route and args.production:
        print("参数冲突：--route（oracle 对照）与 --production（实际入口）不能同时开启")
        return 2

    from evals.eng.report import REPORTS_DIR, build_report, render_markdown, save_report
    from evals.eng.runner import is_quota_error, run_task
    from evals.eng.tasks import load_tasks

    ids = [c.strip() for c in args.cases.split(",") if c.strip()]
    tasks = load_tasks(ids or None, suite=args.suite)
    if args.list:
        for t in tasks:
            print(f"{t.id:28s} {t.suite:10s} {t.difficulty:6s} {t.category:10s} {t.title}")
        return 0

    mode = "ref" if args.dry_ref else "live"
    production = bool(args.production) and mode == "live"
    route = bool(args.route) and mode == "live"
    routed_live = production or route
    model = ""
    llm_profile = ""
    if mode == "live":
        err = _probe_route_profiles() if routed_live else _probe_qwen()
        if err:
            print(f"模型服务不可用（云端查 Key/base_url/额度；本地先跑 ensure_env 并开隧道）：{err}")
            return 2
        from app.config import resolve_model_profile

        p = resolve_model_profile()
        if production:
            llm_profile = f"production({'+'.join(route_profiles())})"
        elif route:
            llm_profile = f"oracle_route({'+'.join(route_profiles())})"
        else:
            llm_profile = p.name
        model = str(p.model_name or "").rsplit("/", 1)[-1]

    protocol_label = "production" if production else ("oracle" if route else mode)
    print(
        f"=== EVAL-ENG mode={mode} protocol={protocol_label} profile={llm_profile or '-'} "
        f"tasks={len(tasks)} repeat={args.repeat} ==="
    )
    runs = []
    aborted = ""
    for task in tasks:
        for attempt in range(1, args.repeat + 1):
            r = run_task(
                task,
                mode=mode,
                attempt=attempt,
                route=route,
                production=production,
                escalate=not args.no_escalate,
            )
            if not r.model_version and model:
                r.model_version = model
            runs.append(r)
            mark = "PASS" if r.passed else "FAIL"
            steps = r.metrics.get("steps", "-")
            fails = [c["name"] for c in r.grade.get("checks", []) if not c["passed"]]
            route_info = (
                f" tier={'low↑mid' if r.escalated else r.route_tier}"
                f" cost=¥{r.metrics.get('route_cost_cny', 0):.4f}"
                f" cloud={r.metrics.get('route_cloud_calls', 0)}"
                f" local={r.metrics.get('route_local_calls', 0)}"
                if routed_live
                else ""
            )
            print(
                f"[{mark}] {task.id} #{attempt} steps={steps} "
                f"t={r.metrics.get('elapsed_s')}s status={r.status or '-'} "
                f"ver={r.verification or '-'} patch={r.patch_digest[:8] or '-'}{route_info}"
                + (f" fail={r.failure_category}:{fails}" if not r.passed else ""),
                flush=True,
            )
            if r.failure_category == "infra_error" and (
                is_quota_error(r.error) or _probe_qwen()
            ):
                aborted = f"模型服务在 {task.id} #{attempt} 时不可用（或额度耗尽），已中止"
                break
        if aborted:
            break

    report_mode = "live_production" if production else ("live_route" if route else mode)
    report = build_report(
        runs,
        mode=report_mode,
        repeat=args.repeat,
        model=model,
        llm_profile=llm_profile,
    )
    if aborted:
        report["aborted"] = aborted
        print(f"!!! {aborted}；报告存到 aborted/，不参与后续对比")
    if not args.no_save:
        target = REPORTS_DIR / "aborted" if aborted else REPORTS_DIR
        path = save_report(report, reports_dir=target)
        print(f"report: {path}")
    print(render_markdown(report))
    s = report["summary"]
    return s["tasks_total"] - s["tasks_pass_at_k"]


if __name__ == "__main__":
    sys.exit(main())
