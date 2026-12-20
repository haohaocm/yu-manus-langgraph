"""DIFF-CLF T1：对 EVAL-ENG 12 道题跑规则难度分类器，输出一致率、判低率、判高率与逐题理由。"""

from __future__ import annotations

from typing import Any

from app.routing.difficulty import classify_difficulty
from app.routing.tiers import parse_difficulty
from evals.eng.tasks import EngTask, load_tasks

_RANK = {"low": 0, "mid": 1, "high": 2}


def evaluate_difficulty_clf(tasks: list[EngTask] | None = None) -> dict[str, Any]:
    """
    对比分类器结果与题库人工标注（easy→low / medium→mid / hard→high）。

    返回逐题明细与汇总指标：``match_rate``（一致率）、``under_rate``（判低率）、``over_rate``（判高率）。
    """
    task_list = tasks if tasks is not None else load_tasks(None)
    rows: list[dict[str, Any]] = []
    matched = under = over = 0
    for t in task_list:
        expected = parse_difficulty(t.difficulty)
        verdict = classify_difficulty(t.prompt)
        actual = verdict.tier
        diff = _RANK[actual] - _RANK[expected]
        if diff == 0:
            matched += 1
            tag = "OK"
        elif diff < 0:
            under += 1
            tag = "UNDER"
        else:
            over += 1
            tag = "OVER"
        rows.append(
            {
                "task_id": t.id,
                "expected": expected,
                "actual": actual,
                "tag": tag,
                "score": verdict.score,
                "source": verdict.source,
                "reasons": verdict.reasons,
            }
        )
    total = len(rows)
    return {
        "total": total,
        "matched": matched,
        "under": under,
        "over": over,
        "match_rate": round(matched / total, 4) if total else 0.0,
        "under_rate": round(under / total, 4) if total else 0.0,
        "over_rate": round(over / total, 4) if total else 0.0,
        "rows": rows,
    }


def main() -> int:
    """命令行入口：打印逐题得分与理由，以及一致率 / 判低率 / 判高率。"""
    res = evaluate_difficulty_clf()
    print(f"{'题目':26s} {'标注':5s} {'判定':5s} {'结果':5s} {'分':>2s}  理由")
    print("-" * 88)
    for r in res["rows"]:
        reasons = ", ".join(r["reasons"])
        print(f"{r['task_id']:26s} {r['expected']:5s} {r['actual']:5s} {r['tag']:5s} {r['score']:>2d}  {reasons}")
    print("-" * 88)
    print(
        f"一致率: {res['matched']}/{res['total']} ({res['match_rate']:.1%}) | "
        f"判低率: {res['under']}/{res['total']} ({res['under_rate']:.1%}) | "
        f"判高率: {res['over']}/{res['total']} ({res['over_rate']:.1%})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
