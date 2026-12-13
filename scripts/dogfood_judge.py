"""
DOGFOOD-JUDGE 正式脚本：Agent 写盘后本机 judge_file 对照 catalog。

用法（仓库根）:
  .\\.venv\\Scripts\\python.exe scripts\\dogfood_judge.py --dry-ref
  .\\.venv\\Scripts\\python.exe scripts\\dogfood_judge.py --cases climbing_stairs,trapping_rain_water
  .\\.venv\\Scripts\\python.exe scripts\\dogfood_judge.py --ref-only trapping_rain_water

只有 JudgeReport.passed 才记绿；不信 Agent 自写 assert / print OK。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

# 保证从仓库根 / scripts 均可 import evals
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from evals.algo.catalog import get_algo_catalog
from evals.algo.judge import judge_file, judge_reference

# 本机 Agent 勿走系统 HTTP_PROXY（否则常 502 Bad Gateway）
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
urllib.request.install_opener(_opener)

DEFAULT_BASE = "http://127.0.0.1:8200"
WS = _ROOT / "artifacts" / "agent_workspace"
DEFAULT_PICK = [
    "climbing_stairs",  # easy
    "coin_change",  # medium
    "trapping_rain_water",  # hard
    "first_missing_positive",  # hard
]
RESULT_PATH = _ROOT / "artifacts" / "dogfood_judge_result.json"


def _parse_cases(raw: str | None) -> list[str]:
    """解析 --cases 逗号列表；空则用默认挑题。"""
    if not raw or not raw.strip():
        return list(DEFAULT_PICK)
    return [c.strip() for c in raw.split(",") if c.strip()]


def run_agent(case_id: str, base: str, max_steps: int) -> dict[str, Any]:
    """调用 /agent/run，要求写 outputs/{entry}.py 并 terminate。"""
    cat = {c.id: c for c in get_algo_catalog()}[case_id]
    path = f"outputs/{cat.entry}.py"
    msg = f"""请完成算法题「{cat.title}」（{cat.difficulty}），全自动：
1. 用 write_file 写 {path}，{cat.prompt}
2. 可用 run_shell（working_directory=.）做本地抽查，但最终以评测为准。
3. 写完后 terminate(outcome=success, reason=已写入{path})。
禁止黑名单命令；不要 MCP。
"""
    tid = f"judge-{case_id}-{int(time.time()) % 100000}"
    body = json.dumps(
        {"thread_id": tid, "max_steps": max_steps, "message": msg},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base.rstrip('/')}/agent/run",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=700) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {
            "id": case_id,
            "thread_id": tid,
            "agent_error": str(exc),
            "sec": round(time.time() - t0, 1),
            "judge_passed": False,
        }
    logs = data.get("step_logs") or []
    hitl = any("waiting_hitl" in str(x) for x in logs) or data.get("status") == "waiting_hitl"
    return {
        "id": case_id,
        "title": cat.title,
        "difficulty": cat.difficulty,
        "entry": cat.entry,
        "thread_id": tid,
        "status": data.get("status"),
        "end_reason": data.get("end_reason"),
        "steps": data.get("steps"),
        "sec": round(time.time() - t0, 1),
        "hitl": hitl,
        "answer_head": (data.get("answer") or "")[:120],
        "file": str(WS / path),
    }


def judge_written(case_id: str, entry: str) -> dict[str, Any]:
    """对工作区 outputs/{entry}.py 跑 judge_file。"""
    fpath = WS / "outputs" / f"{entry}.py"
    if not fpath.is_file():
        return {
            "judge_passed": False,
            "judge_summary": f"FAIL {case_id}: missing file {fpath}",
        }
    report = judge_file(fpath, case_id)
    out: dict[str, Any] = {
        "judge_passed": report.passed,
        "judge_summary": report.summary(),
    }
    if report.failures:
        out["judge_first_fail"] = report.failures[0].error
    if report.load_error:
        out["judge_load_error"] = report.load_error
    return out


def run_dry_ref(cases: list[str]) -> list[dict[str, Any]]:
    """离线：对参考解跑 judge_reference，不启 Agent。"""
    rows: list[dict[str, Any]] = []
    for cid in cases:
        print(f"=== dry-ref {cid} ===", flush=True)
        report = judge_reference(cid)
        cat = {c.id: c for c in get_algo_catalog()}[cid]
        row = {
            "id": cid,
            "title": cat.title,
            "difficulty": cat.difficulty,
            "mode": "dry-ref",
            "judge_passed": report.passed,
            "judge_summary": report.summary(),
        }
        print(row["judge_summary"], flush=True)
        rows.append(row)
    return rows


def run_live(cases: list[str], base: str, max_steps: int, sleep_s: float) -> list[dict[str, Any]]:
    """真跑：Agent 写盘 → judge_file。"""
    rows: list[dict[str, Any]] = []
    for cid in cases:
        print(f"=== agent {cid} ===", flush=True)
        row = run_agent(cid, base=base, max_steps=max_steps)
        print(json.dumps({k: row[k] for k in row if k != "answer_head"}, ensure_ascii=False), flush=True)
        if "entry" in row:
            row.update(judge_written(cid, row["entry"]))
        else:
            row.setdefault("judge_passed", False)
            row.setdefault("judge_summary", f"FAIL {cid}: no entry from agent")
        print(row.get("judge_summary"), flush=True)
        rows.append(row)
        if sleep_s > 0:
            time.sleep(sleep_s)
    return rows


def main(argv: list[str] | None = None) -> int:
    """CLI：--dry-ref 离线验判题；默认真跑 DEFAULT_PICK 或 --cases。"""
    p = argparse.ArgumentParser(description="DOGFOOD-JUDGE: Agent 写盘后本机 judge_file")
    p.add_argument(
        "--cases",
        default="",
        help="逗号分隔 case_id；默认 climbing_stairs,coin_change,trapping_rain_water,first_missing_positive",
    )
    p.add_argument(
        "--dry-ref",
        action="store_true",
        help="只对参考解跑 judge_reference（不启服务/Agent）",
    )
    p.add_argument(
        "--ref-only",
        metavar="CASE_ID",
        help="等价于单题 --dry-ref --cases CASE_ID",
    )
    p.add_argument("--base", default=DEFAULT_BASE, help="Agent HTTP 基址")
    p.add_argument("--max-steps", type=int, default=16)
    p.add_argument("--sleep", type=float, default=2.0, help="题与题间隔秒")
    p.add_argument(
        "--out",
        default=str(RESULT_PATH),
        help="结果 JSON 路径",
    )
    args = p.parse_args(argv)

    if args.ref_only:
        cases = [args.ref_only]
        dry = True
    else:
        cases = _parse_cases(args.cases)
        dry = bool(args.dry_ref)

    unknown = [c for c in cases if c not in {x.id for x in get_algo_catalog()}]
    if unknown:
        print("unknown case_id:", ", ".join(unknown), file=sys.stderr)
        return 2

    if dry:
        rows = run_dry_ref(cases)
    else:
        rows = run_live(cases, base=args.base, max_steps=args.max_steps, sleep_s=args.sleep)

    ok = sum(1 for r in rows if r.get("judge_passed"))
    print("SUMMARY", f"judge_passed={ok}/{len(rows)}", flush=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", out, flush=True)
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
