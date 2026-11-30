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

from langchain_core.messages import ToolMessage

from app.evaluation.evaluate import _parse_exit_code, evaluate_tool_result
from app.plan.models import Plan
from app.graph.ending import TERMINAL

_TEST_HINT = re.compile(
    r"pytest|unittest|跑测|测试|\btests?\b|\btest_",
    re.IGNORECASE,
)
_TEST_CMD_HINT = re.compile(r"pytest|unittest|npm\s+test|cargo\s+test", re.IGNORECASE)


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
