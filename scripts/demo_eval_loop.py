"""
演示验证环评价 I/O（离线、无远程模型）。

打印：工具结果 → classify / acceptance / EvalResult；以及瞬时重试与任务门禁样例。

用法：
  .\\.venv\\Scripts\\python.exe scripts\\demo_eval_loop.py
"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from app.evaluation import (
    acceptance_for_step,
    classify_tool_outcome,
    evaluate_tool_result,
    parse_llm_judge_output,
    retry_transient_tool_messages,
    verify_task,
)
from app.plan import Plan
from tests.test_phase1_manus_graph import ScriptedChatModel


def _banner(title: str) -> None:
    """打印分节标题。"""
    print("\n" + "=" * 60)
    print(title)
    print("=" * 60)


def demo_rule_evals(tmp: Path) -> None:
    """展示规则评价输入输出。"""
    _banner("1) 规则评价 evaluate_tool_result")
    cases = [
        ("read_file", "hello world", {"type": "tool_ok"}),
        ("read_file", "error: missing", {"type": "tool_ok"}),
        ("run_shell", "ok exit_code=0 timed_out=false\n", {"type": "shell_exit_zero"}),
        ("run_shell", "ok exit_code=1 timed_out=false\nfail", {"type": "shell_exit_zero"}),
    ]
    f = tmp / "demo.txt"
    f.write_text("TOKEN-DEMO", encoding="utf-8")
    cases.append(
        (
            "write_file",
            "ok",
            {"type": "file_contains", "path": "demo.txt", "text": "TOKEN-DEMO"},
        )
    )
    for name, content, acc in cases:
        er = evaluate_tool_result(
            tool_name=name,
            content=content,
            acceptance=acc,
            workspace_root=tmp,
        )
        print(f"\ntool={name!r} acceptance={acc}")
        print(f"  content={content!r}"[:120])
        print(f"  → passed={er.passed} rule={er.rule} reason={er.reason}")


def demo_light_read_gate() -> None:
    """展示 V7：纯读强制 tool_ok。"""
    _banner("2) V7 纯读轻验 acceptance_for_step")
    plan = Plan.from_steps(["读配置"])
    heavy = {"type": "file_contains", "path": "x.txt", "text": "nope"}
    acc = acceptance_for_step(
        plan,
        tool_name="read_file",
        plan_acceptance=[heavy],
        light_read_gate=True,
    )
    print(f"step acceptance was {heavy}")
    print(f"read_file + light_read_gate → {acc}")


def demo_classify_and_retry() -> None:
    """展示 V6b 分类与瞬时重试。"""
    _banner("3) V6b classify + transient retry")
    samples = [
        "ok exit_code=-1 timed_out=true\n",
        "error: Connection reset by peer",
        "error: path does not exist: a.txt",
        "ok exit_code=0 timed_out=false\n",
    ]
    for s in samples:
        print(f"  class={classify_tool_outcome(s)!r}  text={s.strip()!r}"[:100])

    calls = {"n": 0}

    @tool
    def flaky(msg: str = "x") -> str:
        """Demo flaky tool."""
        calls["n"] += 1
        if calls["n"] < 2:
            return "error: Connection refused"
        return f"ok {msg}"

    ai = AIMessage(
        content="",
        tool_calls=[
            {"name": "flaky", "args": {"msg": "hi"}, "id": "c1", "type": "tool_call"}
        ],
    )
    first = ToolMessage(
        content="error: Connection refused", tool_call_id="c1", name="flaky"
    )
    out, logs = retry_transient_tool_messages(
        prior_messages=[ai],
        tool_messages=[first],
        tools=[flaky],
        max_retries=2,
    )
    print("\nretry logs:")
    for line in logs:
        print(f"  {line}")
    print(f"final content={out[0].content!r} calls={calls['n']}")


def demo_verify_task(tmp: Path) -> None:
    """展示任务级门禁。"""
    _banner("4) V6 verify_task")
    plan = Plan.from_steps(["改代码", "跑 pytest"])
    incomplete = {**plan.to_state_updates(), "status": "completed", "messages": []}
    r1 = verify_task(incomplete, enabled=True, require_tests=False)
    print(f"incomplete plan → passed={r1.passed} reason={r1.reason}")

    done = {
        **plan.to_state_updates(),
        "plan_step_index": 2,
        "plan_status": ["done", "done"],
        "status": "completed",
        "messages": [
            ToolMessage(
                content="exit_code=0\npytest ok",
                tool_call_id="t1",
                name="run_shell",
            )
        ],
    }
    r2 = verify_task(done, enabled=True, require_tests=None)
    print(f"done+pytest → passed={r2.passed} reason={r2.reason}")


def demo_llm_judge_parse() -> None:
    """展示 V8 解析（不启真模型）。"""
    _banner("5) V8 parse_llm_judge_output")
    for line in ("PASS: looks fine", "FAIL: missing assert", '{"passed":true,"reason":"ok"}'):
        er = parse_llm_judge_output(line)
        print(f"  in={line!r} → passed={er.passed} reason={er.reason}")

    model = ScriptedChatModel(responses=[AIMessage(content="PASS: scripted")])
    er = evaluate_tool_result(
        tool_name="write_file",
        content="ok",
        acceptance={"type": "llm_judge", "criteria": "ok"},
        llm=model,
        llm_judge_enabled=True,
    )
    print(f"  scripted judge → passed={er.passed} reason={er.reason}")


def main() -> None:
    """跑完全部 demo 小节。"""
    tmp = Path("artifacts/demo_eval_loop_ws")
    tmp.mkdir(parents=True, exist_ok=True)
    print("VERIFY demo_eval_loop (offline)")
    print(f"workspace scratch: {tmp.resolve()}")
    demo_rule_evals(tmp)
    demo_light_read_gate()
    demo_classify_and_retry()
    demo_verify_task(tmp)
    demo_llm_judge_parse()
    print("\n" + "=" * 60)
    print("demo done")
    print("=" * 60)


if __name__ == "__main__":
    main()
