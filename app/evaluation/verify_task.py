"""
任务级收工门禁：整单证据不足则不许进入 summarize。

判定分层（可配置）：硬进度全 done →（如需）测试类命令成功 →（如需）关键文件存在/包含。
不做 LLM 评级。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from langchain_core.messages import AIMessage, ToolMessage

from app.evaluation.evaluate import _parse_exit_code, evaluate_tool_result
from app.plan.models import Plan
from app.graph.ending import TERMINAL

_TEST_HINT = re.compile(
    r"pytest|unittest|跑测|测试|\btests?\b|\btest_",
    re.IGNORECASE,
)
_TEST_CMD_HINT = re.compile(r"pytest|unittest|npm\s+test|cargo\s+test", re.IGNORECASE)
# pytest 退出码 5 = no tests collected（没有可跑的测试），不是测试失败
_PYTEST_NO_TESTS_EXIT = 5
# 无测试文件仓库里，只有「真正执行了代码」的命令才算手动验证（cat / ls 不算）；
# 只看命令开头或 && ; | 之后的可执行程序名，避免 cat lru.py 里的 .py 误命中
_COMMAND_FIELD = re.compile(r"command=(['\"])(.*)", re.IGNORECASE)
_RUN_CODE_HINT = re.compile(
    r"(?:^|[;&|]\s*)(?:python[\d.]*|py|pytest|node|npm|go|cargo|java|mvn|gradle)\b",
    re.IGNORECASE,
)


def _shell_runs_code(head: str) -> bool:
    """run_shell 结果首行里的 command 是否在执行代码（python / node / go run 等）。"""
    m = _COMMAND_FIELD.search(head or "")
    command = (m.group(2) if m else head or "").strip()
    return bool(_RUN_CODE_HINT.search(command))


@dataclass(frozen=True)
class VerifyTaskResult:
    """任务级门禁结果。"""

    passed: bool
    reason: str
    checks: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """写入 state 的字典。"""
        return {
            "passed": bool(self.passed),
            "reason": str(self.reason),
            "checks": list(self.checks),
        }


def plan_needs_test_evidence(steps: Sequence[str]) -> bool:
    """计划步骤文案是否暗示需要测试证据。"""
    for s in steps:
        if _TEST_HINT.search(str(s) or ""):
            return True
    return False


def _plan_hard_progress_ok(plan: Plan) -> tuple[bool, str]:
    """硬进度：未 skip 时须全部 done。"""
    if plan.skipped or not plan.steps:
        return True, "plan skipped or empty"
    if plan.is_complete and all(s == "done" for s in plan.statuses):
        return True, "all plan steps done"
    return (
        False,
        f"plan incomplete: index={plan.step_index}/{len(plan.steps)} "
        f"statuses={list(plan.statuses)}",
    )


def _iter_tool_messages(state: dict[str, Any]) -> list[ToolMessage]:
    """收集 state 中的 ToolMessage。"""
    out: list[ToolMessage] = []
    for msg in state.get("messages") or []:
        if isinstance(msg, ToolMessage):
            out.append(msg)
    return out


def _test_command_succeeded(state: dict[str, Any]) -> tuple[bool, str]:
    """
    是否存在测试类工具证据且成功。

    看 run_shell（或内容含 pytest 等）且 exit_code=0；无 exit 字段则看非 error:。
    """
    for msg in _iter_tool_messages(state):
        name = (msg.name or "").strip()
        text = str(msg.content or "")
        looks_test = bool(_TEST_CMD_HINT.search(text)) or (
            name == "run_shell" and bool(_TEST_HINT.search(text))
        )
        if not looks_test and name != "run_shell":
            continue
        if not looks_test and name == "run_shell":
            # 仅当内容像测试命令时才算
            continue
        code = _parse_exit_code(text)
        if code is not None:
            if code == 0:
                return True, f"test ok via {name} exit_code=0"
            continue
        first = text.strip().splitlines()[0].lower() if text.strip() else ""
        if first.startswith("error:"):
            continue
        return True, f"test ok via {name} (no exit_code; non-error)"
    for line in state.get("step_logs") or []:
        text = str(line)
        if not _TEST_CMD_HINT.search(text):
            continue
        code = _parse_exit_code(text)
        if code == 0:
            return True, "test ok in step_logs"
    return False, "no successful test-like tool evidence"


def _required_files_ok(
    required: Sequence[dict[str, Any]],
    *,
    workspace_root: Path | None,
) -> tuple[bool, str]:
    """关键文件存在；若带 text 则还须包含。"""
    if not required:
        return True, "no required files"
    for item in required:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        text = item.get("text")
        if text is not None and str(text) != "":
            er = evaluate_tool_result(
                tool_name="verify_task",
                content="ok",
                acceptance={
                    "type": "file_contains",
                    "path": path,
                    "text": str(text),
                },
                workspace_root=workspace_root,
            )
        else:
            er = evaluate_tool_result(
                tool_name="verify_task",
                content="ok",
                acceptance={"type": "file_exists", "path": path},
                workspace_root=workspace_root,
            )
        if not er.passed:
            return False, er.reason
    return True, "required files ok"


def _workspace_has_tests(workspace_root: Path | None) -> bool:
    """工作区是否存在常见位置的 Python 测试文件。"""
    if workspace_root is None:
        return False
    patterns = (
        "test_*.py",
        "*_test.py",
        "tests/test_*.py",
        "tests/*_test.py",
        "test/test_*.py",
        "test/*_test.py",
    )
    return any(
        path.is_file()
        for pattern in patterns
        for path in workspace_root.glob(pattern)
    )


def _resolved_tool_names(messages: Sequence[Any]) -> dict[str, str]:
    """从 AIMessage.tool_calls 建 tool_call_id → 工具名映射（ToolMessage.name 缺失时兜底）。"""
    out: dict[str, str] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls or []:
                call_id = str(call.get("id") or "")
                name = str(call.get("name") or "").strip()
                if call_id and name:
                    out[call_id] = name
    return out


def _tail_lines(text: str, count: int = 15) -> str:
    """取文本最后若干行，供门禁失败时回喂模型。"""
    lines = str(text or "").splitlines()
    return "\n".join(lines[-count:])


def _verify_without_test_files(
    messages: Sequence[Any],
    last_write: int,
    *,
    tool_name: Any,
    tool_text: Any,
    checks: list[str],
) -> VerifyTaskResult:
    """
    工作区没有测试文件、但题面提到测试时的收尾判定（调用方已确认 pytest 未报真实失败）。

    ``pytest`` 的 ``exit_code=5``（未收集到测试）不算失败；最后一次写入之后只要有一次
    执行代码的 ``run_shell``（python -c / 跑脚本等）``exit_code=0`` 即视为已手动验证。
    都没有时拦下，并提示用一次手动执行来验证，而不是反复跑 pytest。
    """
    for idx in range(last_write + 1, len(messages)):
        msg = messages[idx]
        if not isinstance(msg, ToolMessage) or tool_name(msg) != "run_shell":
            continue
        text = tool_text(msg)
        head = text.strip().splitlines()[0] if text.strip() else ""
        if _parse_exit_code(text) == 0 and _shell_runs_code(head):
            checks.append("tests:no test files; manual run ok after last write")
            return VerifyTaskResult(
                True,
                "edit gate passed: workspace has no test files; "
                "code ran successfully after the last write",
                checks=tuple(checks),
            )
    checks.append("tests:no test files; no successful run after last write")
    return VerifyTaskResult(
        False,
        "edit gate: this workspace has no test files (pytest exit_code=5 means "
        "'no tests collected', not a failure, so do not keep rerunning pytest). "
        "Verify the change once with run_shell, e.g. `python -c \"import ...; assert ...\"`, "
        "and call terminate after it exits 0",
        checks=tuple(checks),
    )


def verify_edit_evidence(
    turn_messages: Sequence[Any],
    workspace_root: Path | None = None,
    *,
    task_text: str = "",
) -> VerifyTaskResult:
    """
    改代码类任务的本轮收尾证据检查。

    只看传入的本轮消息：
    1. 必须至少有一次 ``write_file`` / ``str_replace`` 成功（ToolMessage 以 ``ok`` 开头）；
    2. 工作区有测试文件或题面提到测试时，最后一次成功写入之后必须有测试命令
       ``exit_code=0`` 的结果。失败时附最后一次测试输出的末尾 15 行。
    3. 例外：工作区没有测试文件，且 pytest 只返回 ``exit_code=5``（未收集到测试）或没跑，
       则改认最后写入后一次执行代码的 ``run_shell`` ``exit_code=0``（手动验证）。
    """
    messages = list(turn_messages or [])
    id_to_name = _resolved_tool_names(messages)

    def tool_name(msg: ToolMessage) -> str:
        return str(msg.name or "").strip() or id_to_name.get(str(msg.tool_call_id or ""), "")

    def tool_text(msg: ToolMessage) -> str:
        return str(msg.content or "")

    write_indices = [
        idx
        for idx, msg in enumerate(messages)
        if isinstance(msg, ToolMessage)
        and tool_name(msg) in {"write_file", "str_replace"}
        and tool_text(msg).lstrip().lower().startswith("ok")
    ]
    if not write_indices:
        return VerifyTaskResult(
            False,
            "edit gate: no successful write_file/str_replace in the current turn; "
            "complete the requested file change before finishing "
            "(read_file first when using str_replace)",
            checks=("edit_write:none",),
        )

    checks = [f"edit_write:ok count={len(write_indices)}"]
    has_test_files = _workspace_has_tests(workspace_root)
    needs_tests = has_test_files or bool(_TEST_HINT.search(task_text or ""))
    if not needs_tests:
        checks.append("tests:not required")
        return VerifyTaskResult(
            True,
            "edit gate passed: successful write in current turn; tests not required",
            checks=tuple(checks),
        )

    last_write = write_indices[-1]
    attempts: list[tuple[int, str, int | None]] = []
    for idx in range(last_write + 1, len(messages)):
        msg = messages[idx]
        if not isinstance(msg, ToolMessage) or tool_name(msg) != "run_shell":
            continue
        text = tool_text(msg)
        if _TEST_CMD_HINT.search(text):
            attempts.append((idx, text, _parse_exit_code(text)))

    if any(code == 0 for _, _, code in attempts):
        checks.append("tests:ok after last write")
        return VerifyTaskResult(
            True,
            "edit gate passed: write and post-write test evidence in current turn",
            checks=tuple(checks),
        )
    # 无测试文件 + pytest 只说「没收集到测试」(exit 5) 或压根没跑：改看手动执行证据
    no_tests_collected = not attempts or attempts[-1][2] == _PYTEST_NO_TESTS_EXIT
    if not has_test_files and no_tests_collected:
        return _verify_without_test_files(
            messages, last_write, tool_name=tool_name, tool_text=tool_text, checks=checks
        )
    if attempts:
        tail = _tail_lines(attempts[-1][1])
        checks.append("tests:failed after last write")
        return VerifyTaskResult(
            False,
            "edit gate: tests ran after the last write but did not pass "
            f"(exit_code={attempts[-1][2]}); fix the code and rerun tests. "
            f"Last test output:\n{tail}",
            checks=tuple(checks),
        )
    checks.append("tests:missing after last write")
    return VerifyTaskResult(
        False,
        "edit gate: code was written but no test command ran after the last write; "
        "run the tests now and only finish after they pass",
        checks=tuple(checks),
    )


def verify_task(
    state: dict[str, Any] | None,
    *,
    enabled: bool = True,
    require_plan_done: bool = True,
    require_tests: bool | None = None,
    required_files: Sequence[dict[str, Any]] | None = None,
    workspace_root: Path | None = None,
) -> VerifyTaskResult:
    """
    对整单做收工前核查。

    - ``enabled=False``：直接通过（门禁关闭）。
    - 非成功类终态（abandoned 等）：放行总结失败原因。
    - ``require_tests``：None 时若计划步骤含测/pytest 则要求测试证据。
    """
    raw = state or {}
    if not enabled:
        return VerifyTaskResult(True, "verify_task disabled", checks=("skip",))

    status = str(raw.get("status") or "")
    if status in TERMINAL and status not in {"completed", "finished"}:
        return VerifyTaskResult(
            True,
            f"non-success terminal status={status}",
            checks=("terminal_skip",),
        )

    checks: list[str] = []
    plan = Plan.from_state(raw)

    if require_plan_done:
        ok, why = _plan_hard_progress_ok(plan)
        checks.append(f"plan:{why}")
        if not ok:
            return VerifyTaskResult(False, why, checks=tuple(checks))

    need_tests = (
        bool(require_tests)
        if require_tests is not None
        else plan_needs_test_evidence(plan.steps)
    )
    if need_tests:
        ok, why = _test_command_succeeded(raw)
        checks.append(f"tests:{why}")
        if not ok:
            return VerifyTaskResult(False, why, checks=tuple(checks))
    else:
        checks.append("tests:not required")

    files = list(required_files or raw.get("plan_verify_files") or [])
    ok, why = _required_files_ok(files, workspace_root=workspace_root)
    checks.append(f"files:{why}")
    if not ok:
        return VerifyTaskResult(False, why, checks=tuple(checks))

    return VerifyTaskResult(True, "task verify passed", checks=tuple(checks))
