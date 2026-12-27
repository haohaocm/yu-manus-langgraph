"""
任务级收工门禁：整单证据不足则不许进入 summarize。

判定分层（可配置）：硬进度全 done →（如需）测试类命令成功 →（如需）关键文件存在/包含。
不做 LLM 评级。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from langchain_core.messages import AIMessage, ToolMessage

from app.evaluation.evaluate import _parse_exit_code, evaluate_tool_result
from app.evaluation.proof import (
    extract_shell_command,
    extract_tool_proof,
    is_zero_tests_output,
    snapshot_workspace_digests,
    workspace_digest,
)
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


def _extract_shell_command(text: str) -> str:
    """从 run_shell 结果首行提取规范化 command 字符串（复用 app.evaluation.proof）。"""
    return extract_shell_command(text)


def _is_zero_tests_output(text: str) -> bool:
    """判断测试命令输出是否实际执行了 0 个测试用例（复用 app.evaluation.proof）。"""
    return is_zero_tests_output(text)


def _shell_runs_code(head: str) -> bool:
    """run_shell 结果首行里的 command 是否在执行代码（python / node / go run 等）。"""
    m = _COMMAND_FIELD.search(head or "")
    command = (m.group(2) if m else head or "").strip()
    return bool(_RUN_CODE_HINT.search(command))


VerificationStatus = Literal["verified", "failed", "unverified", "not_required"]

VERIFICATION_VALUES: frozenset[str] = frozenset(
    {"verified", "failed", "unverified", "not_required"}
)


@dataclass(frozen=True)
class VerificationOutcome:
    """
    S0-T4 VERIFY-STATE 统一验证结论（API、SSE、页面与总结共用）。

    - ``verified``：已通过对应自动化测试验证（且绑定当前内容版本）；
    - ``failed``：验证明确失败（如测试失败连续拦截后放行、任务放弃/报错）；
    - ``unverified``：未完成自动化验证（如取消、预算/超时、无测试仓库、缺测试/证据过期放行）；
    - ``not_required``：纯问答/只读探索等无需验证的任务。
    """

    verification: VerificationStatus
    reason: str

    def as_dict(self) -> dict[str, str]:
        """转为可写入状态与接口响应的字典。"""
        return {
            "verification": str(self.verification),
            "verification_reason": str(self.reason),
        }


def resolve_verification_state(
    state: Mapping[str, Any] | None = None,
    *,
    status: str | None = None,
    end_reason: str | None = None,
    last_task_verify: Mapping[str, Any] | None = None,
    task_type: str | None = None,
    wrote_files: Sequence[str] | None = None,
    gate_waived: bool = False,
    judge_skipped: bool = False,
    edit_applied: bool = False,
) -> VerificationOutcome:
    """
    计算本轮运行的统一验证结论（``verification`` 与 ``verification_reason``）。

    作为 API、SSE、前端页面、总结器与运行日志的唯一事实来源：
    1. 优先识别非正常终态（``cancelled`` / ``budget_exceeded`` / ``waiting_hitl`` / ``abandoned`` / ``error``），
       保留取消、超时或预算原因，绝不误报 ``verified``；
    2. 正常结束（``completed`` / ``finished``）时按 ``last_task_verify.checks`` 与放行标记判定：
       - 连续拦截后放行：若存在实际测试失败 → ``failed``，否则 → ``unverified``；
       - 无测试仓库（仅手动执行或 ``tests:not required``）→ ``unverified``（绝不误报已验证）；
       - 自动化测试通过（``tests:ok after last write`` 或 ``tests:ok``）且未放行/未跳过裁判 → ``verified``；
       - 纯问答/只读未改文件且无验证要求 → ``not_required``。
    """
    st_map = state or {}
    eff_status = str(status if status is not None else st_map.get("status") or "completed").strip()
    eff_end = str(end_reason if end_reason is not None else st_map.get("end_reason") or "").strip()
    eff_type = str(task_type if task_type is not None else st_map.get("task_type") or "").strip()
    tv = last_task_verify if last_task_verify is not None else (st_map.get("last_task_verify") or {})
    if not isinstance(tv, Mapping):
        tv = {}
    checks = [str(c) for c in (tv.get("checks") or [])]
    tv_reason = str(tv.get("reason") or "").strip()
    tv_passed = tv.get("passed")
    wrote = list(wrote_files or [])

    # 1) 非正常终态：保留取消、超时、预算、放弃或错误原因
    if eff_status == "cancelled":
        why = eff_end or "user cancelled"
        return VerificationOutcome("unverified", f"任务已取消（{why}），未完成验证")
    if eff_status == "budget_exceeded":
        why = eff_end or "budget or time limit exceeded"
        return VerificationOutcome("unverified", f"达到步数/预算或超时限制（{why}），未完成验证")
    if eff_status == "waiting_hitl":
        why = eff_end or "waiting for human approval"
        return VerificationOutcome("unverified", f"等待人工审批（{why}），尚未验证")
    if eff_status in {"abandoned", "error"}:
        why = eff_end or tv_reason or eff_status
        return VerificationOutcome("failed", f"任务未正常完成（{eff_status}：{why}）")

    # 2) 从 checks / 文案中识别是否经过改代码门禁、放行或测试失败
    waived = (
        bool(gate_waived)
        or "edit gate waived" in tv_reason.lower()
        or "VERIFY-GATE 拦截" in eff_end
    )
    skipped_judge = bool(judge_skipped) or "未通过 AI 完成裁判复核" in eff_end
    has_test_failed = any(c.startswith("tests:failed") for c in checks)
    has_missing_or_stale = any(
        c.startswith(
            (
                "tests:missing",
                "tests:stale",
                "tests:zero tests",
                "tests:required check not rerun",
                "tests:no test files; no successful run",
                "edit_write:none",
            )
        )
        for c in checks
    )
    has_edit_write_ok = any(c.startswith("edit_write:ok") for c in checks)
    has_manual_no_test_repo = any(
        c == "tests:no test files; manual run ok after last write" for c in checks
    )
    has_auto_test_ok = any(
        c in {"tests:ok after last write", "tests:ok"} for c in checks
    )
    digest_tags = [c for c in checks if c.startswith("proof:digest=")]

    # 2a) 连续拦截达到上限后强制放行，或门禁/计划核查未通过
    if waived or tv_passed is False:
        detail = eff_end or tv_reason or "未通过收尾验证门禁"
        if has_test_failed:
            return VerificationOutcome("failed", f"自动化测试失败（{detail}）")
        return VerificationOutcome("unverified", f"未通过自动化验证（{detail}）")

    if skipped_judge:
        detail = eff_end or "AI 完成裁判连续拦截后跳过"
        return VerificationOutcome("unverified", f"完成度复核未通过（{detail}）")

    if has_test_failed:
        return VerificationOutcome("failed", tv_reason or "自动化测试未通过")

    if has_missing_or_stale:
        return VerificationOutcome("unverified", tv_reason or "缺少有效自动化测试证据或证据已过期")

    # 2b) 通过自动化测试验证（且非放行、非跳过）→ 优先于旧计划门禁的 tests:not required
    if has_auto_test_ok:
        suffix = f"（{digest_tags[-1]}）" if digest_tags else ""
        return VerificationOutcome("verified", f"已通过最新文件版本的自动化测试验证{suffix}")

    # 2c) 无测试仓库的改代码收尾：允许完成，但绝不误报已验证（verified）
    if has_manual_no_test_repo:
        return VerificationOutcome(
            "unverified",
            "工作区无测试文件，仅完成手动执行检查，未经过自动化测试套件验证",
        )
    if has_edit_write_ok:
        return VerificationOutcome(
            "unverified",
            "工作区无测试文件且未运行自动化测试，改动未经自动化测试验证",
        )

    # 2d) 若状态已显式带合法 verification 且未传 last_task_verify（例如从历史快照读取）
    if not tv and not edit_applied and not wrote:
        explicit = str(st_map.get("verification") or "").strip()
        if explicit in VERIFICATION_VALUES:
            explicit_reason = str(st_map.get("verification_reason") or "").strip()
            return VerificationOutcome(explicit, explicit_reason or eff_end or explicit)  # type: ignore[arg-type]

    # 2e) 发生了文件改动或属于 edit 任务，但没有任何自动化测试通过记录（例如关闭了改代码门禁）
    if edit_applied or wrote or eff_type == "edit":
        return VerificationOutcome("unverified", "已涉及代码修改任务，但未运行或未记录自动化测试验证")

    # 2f) 纯问答 / 只读探索 / 规则早退等，无需验证
    return VerificationOutcome("not_required", "纯问答/只读任务，未修改文件，无需验证")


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


def _resolved_tool_calls(messages: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """从 AIMessage.tool_calls 建 tool_call_id → {name, args} 映射（ToolMessage.name 缺失时兜底）。"""
    out: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls or []:
                call_id = str(call.get("id") or "")
                if call_id:
                    out[call_id] = {
                        "name": str(call.get("name") or "").strip(),
                        "args": dict(call.get("args") or {}),
                    }
    return out


def _resolved_tool_names(messages: Sequence[Any]) -> dict[str, str]:
    """从 AIMessage.tool_calls 建 tool_call_id → 工具名映射。"""
    return {
        cid: info["name"]
        for cid, info in _resolved_tool_calls(messages).items()
        if info.get("name")
    }


def _tail_lines(text: str, count: int = 15) -> str:
    """取文本最后若干行，供门禁失败时回喂模型。"""
    lines = str(text or "").splitlines()
    return "\n".join(lines[-count:])


def _verify_without_test_files(
    messages: Sequence[Any],
    last_mutation_idx: int,
    *,
    tool_name: Any,
    tool_args: Any,
    tool_text: Any,
    current_digest: str,
    checks: list[str],
) -> VerifyTaskResult:
    """
    工作区没有测试文件、但题面提到测试时的收尾判定（调用方已确认 pytest 未报真实失败）。

    ``pytest`` 的 ``exit_code=5``（未收集到测试）不算失败；最后一次改动之后只要有一次
    执行代码的 ``run_shell``（python -c / 跑脚本等）``exit_code=0`` 且内容摘要未过期即视为已手动验证。
    都没有时拦下，并提示用一次手动执行来验证，而不是反复跑 pytest。
    """
    stale_seen = False
    for idx in range(last_mutation_idx + 1, len(messages)):
        msg = messages[idx]
        if not isinstance(msg, ToolMessage) or tool_name(msg) != "run_shell":
            continue
        text = tool_text(msg)
        proof = extract_tool_proof(msg, tool_name="run_shell", call_args=tool_args(msg))
        head = text.strip().splitlines()[0] if text.strip() else ""
        code = proof.get("exit_code")
        if code is None:
            code = _parse_exit_code(text)
        runs_code = proof.get("check_scope") == "manual" or _shell_runs_code(head)
        if code == 0 and runs_code:
            p_digest = str(proof.get("content_digest") or "")
            if current_digest and p_digest and p_digest != current_digest:
                stale_seen = True
                continue
            checks.append("tests:no test files; manual run ok after last write")
            return VerifyTaskResult(
                True,
                "edit gate passed: workspace has no test files; "
                "code ran successfully after the last write",
                checks=tuple(checks),
            )
    if stale_seen:
        checks.append("tests:stale after workspace change")
        return VerifyTaskResult(
            False,
            "edit gate: workspace files changed after the last manual verification "
            "(content digest mismatch); rerun verification against the current files",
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
    改代码类任务的本轮收尾证据检查（S0-T3 绑定验证版本）。

    只看传入的本轮消息，并优先读取工具层挂载的结构化 ``tool_proof``（缺失时由文本兜底）：
    1. 必须至少有一次改动证据（``write_file`` / ``str_replace`` 成功，或 ``tool_proof.changed_files`` 非空）；
    2. 任何后续改动（文件写、Shell 改写、MCP 改写、或 ``unknown_mutation=True`` 未知改动）
       都会推进 ``last_mutation_idx``，使此前全部测试证据失效；
    3. 若验证证据带 ``content_digest`` 且 ``workspace_root`` 可读，则比对当前工作区实时摘要，
       内容不一致（未知外部改动）即判定该证据过期；
    4. 工作区有测试文件或题面提到测试时，须按必要检查各自最后一次结果判定：
       最后一次改动后的所有测试命令均须 ``exit_code=0`` 且非零用例，且本轮此前失败过的检查
       （尤其是全量测试）在修复改动后必须全部重跑通过。
    """
    messages = list(turn_messages or [])
    id_to_call = _resolved_tool_calls(messages)

    def tool_name(msg: ToolMessage) -> str:
        info = id_to_call.get(str(msg.tool_call_id or ""), {})
        return str(msg.name or "").strip() or str(info.get("name") or "")

    def tool_args(msg: ToolMessage) -> dict[str, Any]:
        info = id_to_call.get(str(msg.tool_call_id or ""), {})
        return dict(info.get("args") or {})

    def tool_text(msg: ToolMessage) -> str:
        return str(msg.content or "")

    # 扫描每条 ToolMessage 的结构化证据
    records: list[tuple[int, ToolMessage, str, dict[str, Any]]] = []
    mutation_events: list[tuple[int, str, list[str], bool]] = []
    has_explicit_digest = False
    concrete_changed_count = 0

    for idx, msg in enumerate(messages):
        if not isinstance(msg, ToolMessage):
            continue
        tname = tool_name(msg)
        proof = extract_tool_proof(msg, tool_name=tname, call_args=tool_args(msg))
        records.append((idx, msg, tname, proof))
        if proof.get("content_digest"):
            has_explicit_digest = True

        changed = list(proof.get("changed_files") or [])
        is_write_ok = proof.get("kind") == "file_write" and bool(proof.get("ok"))
        is_unknown_mut = bool(proof.get("unknown_mutation"))
        if is_write_ok or changed:
            concrete_changed_count += 1
            mutation_events.append((idx, tname, changed, False))
        elif is_unknown_mut:
            mutation_events.append((idx, tname, [], True))

    if concrete_changed_count == 0:
        return VerifyTaskResult(
            False,
            "edit gate: no successful write_file/str_replace in the current turn; "
            "complete the requested file change before finishing "
            "(read_file first when using str_replace)",
            checks=("edit_write:none",),
        )

    checks = [f"edit_write:ok count={concrete_changed_count}"]
    has_test_files = _workspace_has_tests(workspace_root)
    needs_tests = has_test_files or bool(_TEST_HINT.search(task_text or ""))
    if not needs_tests:
        checks.append("tests:not required")
        return VerifyTaskResult(
            True,
            "edit gate passed: successful write in current turn; tests not required",
            checks=tuple(checks),
        )

    # 仅当至少有一条记录绑定了 content_digest 且工作区存在时，计算实时工作区摘要用于防篡改核对
    current_digest = ""
    if has_explicit_digest and workspace_root is not None and workspace_root.is_dir():
        current_digest = workspace_digest(snapshot_workspace_digests(workspace_root))

    last_mutation_idx, last_mut_tool, last_mut_files, last_mut_unknown = mutation_events[-1]

    # 收集整轮测试检查（区分「最后一次改动前」与「最后一次改动后」）
    # 条目：(idx, cmd, scope, text, code, zero_tests, content_digest)
    pre_attempts: list[tuple[int, str, str, str, int | None, bool, str]] = []
    post_attempts: list[tuple[int, str, str, str, int | None, bool, str]] = []
    for idx, msg, tname, proof in records:
        if tname != "run_shell":
            continue
        text = tool_text(msg)
        scope = str(proof.get("check_scope") or "none")
        is_test = scope in {"full", "partial"} or bool(_TEST_CMD_HINT.search(text))
        if not is_test:
            continue
        if scope not in {"full", "partial"}:
            scope = "full"
        cmd = str(proof.get("command") or "").strip() or extract_shell_command(text)
        code = proof.get("exit_code")
        if code is None:
            code = _parse_exit_code(text)
        zero = bool(proof.get("zero_tests")) or is_zero_tests_output(text)
        digest = str(proof.get("content_digest") or "")
        entry = (idx, cmd, scope, text, code, zero, digest)
        if idx > last_mutation_idx:
            post_attempts.append(entry)
        else:
            pre_attempts.append(entry)

    # 过滤掉与当前工作区内容摘要不符的过期测试证据（未知外部改动使旧证据失效）
    fresh_post: list[tuple[int, str, str, str, int | None, bool, str]] = []
    stale_post: list[tuple[int, str, str, str, int | None, bool, str]] = []
    for entry in post_attempts:
        p_digest = entry[6]
        if current_digest and p_digest and p_digest != current_digest:
            stale_post.append(entry)
        else:
            fresh_post.append(entry)

    # 无测试文件 + 未跑测试，或仅出现「未收集到测试」(exit 5 / 0 用例) 且无真实失败：改看手动执行证据
    only_no_tests = not fresh_post and not stale_post or (
        not stale_post
        and all(
            (code == _PYTEST_NO_TESTS_EXIT or zero) and code not in {1, 2, 3, 4}
            for _, _, _, _, code, zero, _ in fresh_post
        )
    )
    if not has_test_files and not stale_post and only_no_tests:
        return _verify_without_test_files(
            messages,
            last_mutation_idx,
            tool_name=tool_name,
            tool_args=tool_args,
            tool_text=tool_text,
            current_digest=current_digest,
            checks=checks,
        )

    if not fresh_post:
        if stale_post:
            checks.append("tests:stale after workspace change")
            return VerifyTaskResult(
                False,
                "edit gate: workspace content changed after the last test run "
                "(content digest mismatch); prior test proof is stale — rerun tests now",
                checks=tuple(checks),
            )
        checks.append("tests:missing after last write")
        if last_mut_unknown:
            why = (
                f"edit gate: unknown side-effect tool `{last_mut_tool}` ran after prior tests, "
                "invalidating previous verification proof; rerun tests now before finishing"
            )
        elif last_mut_tool == "run_shell" and last_mut_files:
            why = (
                f"edit gate: shell command modified files ({', '.join(last_mut_files[:5])}) "
                "after prior tests, invalidating previous verification proof; "
                "rerun tests now and only finish after they pass"
            )
        else:
            why = (
                "edit gate: code was written but no test command ran after the last write; "
                "run the tests now and only finish after they pass"
            )
        return VerifyTaskResult(False, why, checks=tuple(checks))

    # 按命令取最后一次改动后的各自最新结果
    latest_by_cmd: dict[str, tuple[int, str, str, str, int | None, bool, str]] = {}
    for entry in fresh_post:
        latest_by_cmd[entry[1]] = entry

    last_idx, _, _, last_text, last_code, last_zero, last_digest = fresh_post[-1]
    if last_code != 0:
        tail = _tail_lines(last_text)
        checks.append("tests:failed after last write")
        return VerifyTaskResult(
            False,
            "edit gate: tests ran after the last write but did not pass "
            f"(exit_code={last_code}); fix the code and rerun tests. "
            f"Last test output:\n{tail}",
            checks=tuple(checks),
        )
    if last_zero:
        tail = _tail_lines(last_text)
        checks.append("tests:zero tests after last write")
        return VerifyTaskResult(
            False,
            "edit gate: test command ran 0 tests after the last write "
            "(zero tests collected/executed is not valid verification); "
            "run the actual test suite and verify tests execute and pass. "
            f"Last test output:\n{tail}",
            checks=tuple(checks),
        )

    unresolved_failures = [
        entry
        for entry in latest_by_cmd.values()
        if entry[0] != last_idx and (entry[4] != 0 or entry[5])
    ]
    if unresolved_failures:
        _, fail_cmd, _, fail_text, fail_code, fail_zero, _ = unresolved_failures[-1]
        tail = _tail_lines(fail_text)
        if fail_zero and fail_code == 0:
            checks.append("tests:zero tests after last write")
            return VerifyTaskResult(
                False,
                f"edit gate: test command `{fail_cmd}` ran 0 tests after the last write; "
                f"rerun a valid test command before finishing. Output:\n{tail}",
                checks=tuple(checks),
            )
        checks.append("tests:failed after last write")
        return VerifyTaskResult(
            False,
            f"edit gate: earlier test command `{fail_cmd}` failed after the last write "
            f"(exit_code={fail_code}) and was not rerun to pass; "
            f"a narrower passing run does not clear it. Failed output:\n{tail}",
            checks=tuple(checks),
        )

    # 跨改动核对：本轮此前（修复前）曾失败过的必要检查，在修复改动后必须对应重跑通过
    # - 曾有全量测试失败：修复后必须至少有一条 full 全量测试通过；
    # - 曾有某局部命令失败：修复后必须重跑该命令通过，或由一条 full 全量测试通过覆盖。
    post_passed_cmds = {entry[1] for entry in latest_by_cmd.values()}
    post_has_full_pass = any(entry[2] == "full" for entry in latest_by_cmd.values())

    pre_latest_by_cmd: dict[str, tuple[int, str, str, str, int | None, bool, str]] = {}
    for entry in pre_attempts:
        pre_latest_by_cmd[entry[1]] = entry

    missing_reruns: list[str] = []
    for cmd, entry in pre_latest_by_cmd.items():
        _, _, scope, _, code, zero, _ = entry
        if code == 0 and not zero:
            continue
        if scope == "full":
            if not post_has_full_pass:
                missing_reruns.append(cmd)
        else:
            if not post_has_full_pass and cmd not in post_passed_cmds:
                missing_reruns.append(cmd)

    if missing_reruns:
        checks.append("tests:required check not rerun after fix")
        return VerifyTaskResult(
            False,
            "edit gate: previously failing required check(s) were not rerun after the fix: "
            f"{', '.join(missing_reruns)}; rerun the failing check(s) to confirm they pass",
            checks=tuple(checks),
        )

    checks.append("tests:ok after last write")
    if last_digest:
        checks.append(f"proof:digest={last_digest}")
    return VerifyTaskResult(
        True,
        "edit gate passed: write and post-write test evidence in current turn",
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
