"""
VERIFY 向加厚题：挂在 hard100 之后扩展（离线可判定）。

覆盖：规则评价、轻读门控、瞬时/逻辑分类、任务门禁、llm_judge 解析、验证环推进。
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
    update_plan_after_tools_with_eval,
    verify_task,
)
from app.plan import Plan
from evals.ca7.cases import EvalCase, EvalResult
from evals.ca7.hard100 import _ok
from tests.test_phase1_manus_graph import ScriptedChatModel


def get_hard_verify_cases() -> list[EvalCase]:
    """约 20 道 VERIFY 扩展题（全部 offline）。"""
    out: list[EvalCase] = []

    def run_v01() -> EvalResult:
        ok = evaluate_tool_result(
            tool_name="read_file", content="hello", acceptance={"type": "tool_ok"}
        ).passed
        return _ok("V01_tool_ok", "评价：tool_ok 通过", ok)

    def run_v02() -> EvalResult:
        bad = evaluate_tool_result(
            tool_name="read_file",
            content="error: missing",
            acceptance={"type": "tool_ok"},
        )
        return _ok("V02_tool_err", "评价：error: 契约失败", (not bad.passed))

    def run_v03() -> EvalResult:
        z = evaluate_tool_result(
            tool_name="run_shell",
            content="exit_code=0\nok",
            acceptance={"type": "shell_exit_zero"},
        )
        n = evaluate_tool_result(
            tool_name="run_shell",
            content="exit_code=1\nx",
            acceptance={"type": "shell_exit_zero"},
        )
        return _ok(
            "V03_shell_exit",
            "评价：shell_exit_zero 正反",
            z.passed and (not n.passed),
            f"z={z.passed} n={n.passed}",
        )

    def run_v04() -> EvalResult:
        root = Path("artifacts/ca7_hard_verify_v04")
        root.mkdir(parents=True, exist_ok=True)
        (root / "t.txt").write_text("VERIFY-TOKEN", encoding="utf-8")
        hit = evaluate_tool_result(
            tool_name="write_file",
            content="ok",
            acceptance={
                "type": "file_contains",
                "path": "t.txt",
                "text": "VERIFY-TOKEN",
            },
            workspace_root=root,
        )
        miss = evaluate_tool_result(
            tool_name="write_file",
            content="ok",
            acceptance={
                "type": "file_contains",
                "path": "t.txt",
                "text": "NOPE",
            },
            workspace_root=root,
        )
        return _ok(
            "V04_file_contains",
            "评价：file_contains",
            hit.passed and (not miss.passed),
        )

    def run_v05() -> EvalResult:
        plan = Plan.from_steps(["读"])
        acc = acceptance_for_step(
            plan,
            tool_name="read_file",
            plan_acceptance=[
                {"type": "file_contains", "path": "a", "text": "x"}
            ],
            light_read_gate=True,
        )
        return _ok(
            "V05_light_read",
            "V7：纯读降为 tool_ok",
            acc == {"type": "tool_ok"},
            str(acc),
        )

    def run_v06() -> EvalResult:
        plan = Plan.from_steps(["写"])
        acc = acceptance_for_step(
            plan,
            tool_name="run_shell",
            plan_acceptance=[],
            light_read_gate=True,
        )
        return _ok(
            "V06_shell_default",
            "默认 run_shell→shell_exit_zero",
            acc.get("type") == "shell_exit_zero",
            str(acc),
        )

    def run_v07() -> EvalResult:
        kinds = [
            classify_tool_outcome("timed_out=true"),
            classify_tool_outcome("error: Connection refused"),
            classify_tool_outcome("error: path does not exist"),
            classify_tool_outcome("ok exit_code=0 timed_out=false"),
        ]
        expect = ["transient", "transient", "logic", "ok"]
        return _ok(
            "V07_classify",
            "V6b：错误分类",
            kinds == expect,
            str(kinds),
        )

    def run_v08() -> EvalResult:
        n = {"c": 0}

        @tool
        def flaky(x: str = "1") -> str:
            """flaky."""
            n["c"] += 1
            return "ok done" if n["c"] > 1 else "error: ETIMEDOUT"

        ai = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "flaky",
                    "args": {"x": "1"},
                    "id": "1",
                    "type": "tool_call",
                }
            ],
        )
        out, logs = retry_transient_tool_messages(
            prior_messages=[ai],
            tool_messages=[
                ToolMessage(
                    content="error: ETIMEDOUT", tool_call_id="1", name="flaky"
                )
            ],
            tools=[flaky],
            max_retries=2,
        )
        ok = out[0].content == "ok done" and n["c"] == 2 and bool(logs)
        return _ok("V08_transient_retry", "V6b：瞬时重试成功", ok, f"n={n['c']}")

    def run_v09() -> EvalResult:
        n = {"c": 0}

        @tool
        def logic_fail(x: str = "1") -> str:
            """logic."""
            n["c"] += 1
            return "error: path does not exist: z"

        ai = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "logic_fail",
                    "args": {"x": "1"},
                    "id": "2",
                    "type": "tool_call",
                }
            ],
        )
        out, logs = retry_transient_tool_messages(
            prior_messages=[ai],
            tool_messages=[
                ToolMessage(
                    content="error: path does not exist: z",
                    tool_call_id="2",
                    name="logic_fail",
                )
            ],
            tools=[logic_fail],
            max_retries=3,
        )
        ok = n["c"] == 0 and logs == [] and "path does not exist" in out[0].content
        return _ok("V09_logic_no_retry", "V6b：逻辑不重试", ok)

    def run_v10() -> EvalResult:
        plan = Plan.from_steps(["a", "b"])
        patch = update_plan_after_tools_with_eval(
            {**plan.to_state_updates(), "step_retry_count": 0},
            [("write_file", "ok")],
            max_retries=3,
            advance_mode="eval_pass",
        )
        return _ok(
            "V10_eval_advance",
            "验证环：合格推进",
            patch.get("plan_step_index") == 1
            and patch.get("step_retry_count") == 0,
            str(patch.get("plan_step_index")),
        )

    def run_v11() -> EvalResult:
        plan = Plan.from_steps(["跑"])
        patch = update_plan_after_tools_with_eval(
            {**plan.to_state_updates(), "step_retry_count": 0},
            [("run_shell", "exit_code=3\nfail")],
            max_retries=3,
            advance_mode="eval_pass",
        )
        return _ok(
            "V11_eval_retry",
            "验证环：失败累加重试未标 failed",
            patch.get("step_retry_count") == 1
            and (patch.get("plan_status") or [""])[0] != "failed",
            str(patch.get("step_retry_count")),
        )

    def run_v12() -> EvalResult:
        plan = Plan.from_steps(["跑"])
        patch = update_plan_after_tools_with_eval(
            {**plan.to_state_updates(), "step_retry_count": 2},
            [("run_shell", "exit_code=1\nx")],
            max_retries=3,
            advance_mode="eval_pass",
        )
        return _ok(
            "V12_eval_failed_cap",
            "验证环：达上限标 failed",
            patch.get("step_retry_count") == 3
            and (patch.get("plan_status") or [""])[0] == "failed",
        )

    def run_v13() -> EvalResult:
        plan = Plan.from_steps(["跑"])
        patch = update_plan_after_tools_with_eval(
            {**plan.to_state_updates(), "step_retry_count": 0},
            [("run_shell", "exit_code=1\nx")],
            max_retries=3,
            advance_mode="tool_success",
        )
        return _ok(
            "V13_tool_success_mode",
            "advance_mode=tool_success 忽略 exit",
            patch.get("plan_step_index") == 1,
        )

    def run_v14() -> EvalResult:
        plan = Plan.from_steps(["写", "测"])
        r = verify_task(
            {**plan.to_state_updates(), "status": "completed"},
            enabled=True,
            require_tests=False,
        )
        return _ok(
            "V14_verify_incomplete",
            "V6：计划未完成挡收工",
            (not r.passed) and "incomplete" in r.reason,
            r.reason,
        )

    def run_v15() -> EvalResult:
        plan = Plan.from_steps(["改", "跑 pytest"])
        state = {
            **plan.to_state_updates(),
            "plan_step_index": 2,
            "plan_status": ["done", "done"],
            "status": "completed",
            "messages": [
                ToolMessage(
                    content="exit_code=0\npytest ok",
                    tool_call_id="t",
                    name="run_shell",
                )
            ],
        }
        r = verify_task(state, enabled=True, require_tests=None)
        return _ok("V15_verify_pytest", "V6：done+pytest 通过", r.passed, r.reason)

    def run_v16() -> EvalResult:
        r = verify_task({"status": "abandoned", "plan": ["a"]}, enabled=True)
        return _ok("V16_verify_abandoned", "V6：abandoned 放行", r.passed)

    def run_v17() -> EvalResult:
        r = verify_task({"status": "completed"}, enabled=False)
        return _ok("V17_verify_disabled", "V6：门禁关闭通过", r.passed)

    def run_v18() -> EvalResult:
        a = parse_llm_judge_output("PASS: fine")
        b = parse_llm_judge_output("FAIL: bad")
        c = parse_llm_judge_output('{"passed": true, "reason": "ok"}')
        return _ok(
            "V18_llm_parse",
            "V8：裁判输出解析",
            a.passed and (not b.passed) and c.passed,
        )

    def run_v19() -> EvalResult:
        model = ScriptedChatModel(
            responses=[AIMessage(content="PASS: scripted")]
        )
        er = evaluate_tool_result(
            tool_name="write_file",
            content="ok",
            acceptance={"type": "llm_judge", "criteria": "ok"},
            llm=model,
            llm_judge_enabled=True,
        )
        return _ok(
            "V19_llm_judge_on",
            "V8：开关开则调假模型",
            er.passed and model.idx == 1,
            er.reason,
        )

    def run_v20() -> EvalResult:
        model = ScriptedChatModel(
            responses=[AIMessage(content="PASS: should not run")]
        )
        er = evaluate_tool_result(
            tool_name="write_file",
            content="ok",
            acceptance={"type": "llm_judge"},
            llm=model,
            llm_judge_enabled=False,
        )
        return _ok(
            "V20_llm_judge_off",
            "V8：开关关 fail-closed",
            (not er.passed) and model.idx == 0 and "disabled" in er.reason,
            er.reason,
        )

    specs = [
        ("V01_tool_ok", "评价 tool_ok", run_v01),
        ("V02_tool_err", "评价契约失败", run_v02),
        ("V03_shell_exit", "shell_exit_zero", run_v03),
        ("V04_file_contains", "file_contains", run_v04),
        ("V05_light_read", "纯读轻验", run_v05),
        ("V06_shell_default", "shell 默认规则", run_v06),
        ("V07_classify", "错误分类", run_v07),
        ("V08_transient_retry", "瞬时重试", run_v08),
        ("V09_logic_no_retry", "逻辑不重试", run_v09),
        ("V10_eval_advance", "合格推进", run_v10),
        ("V11_eval_retry", "失败重试计数", run_v11),
        ("V12_eval_failed_cap", "达上限 failed", run_v12),
        ("V13_tool_success_mode", "tool_success 模式", run_v13),
        ("V14_verify_incomplete", "门禁未完成", run_v14),
        ("V15_verify_pytest", "门禁 pytest", run_v15),
        ("V16_verify_abandoned", "abandoned 放行", run_v16),
        ("V17_verify_disabled", "门禁关闭", run_v17),
        ("V18_llm_parse", "llm 解析", run_v18),
        ("V19_llm_judge_on", "llm_judge 开", run_v19),
        ("V20_llm_judge_off", "llm_judge 关", run_v20),
    ]
    for cid, title, fn in specs:
        out.append(EvalCase(cid, title, "offline", title, fn))
    return out
