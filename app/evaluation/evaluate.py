"""
业务评价（规则）：工具成功 ≠ 业务合格时的判定。

由 tools 节点在工具执行后调用；不调 LLM。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from langchain_core.language_models.chat_models import BaseChatModel

from app.plan.models import Plan
from app.plan.progress import tool_result_is_success
from app.tools.path_sandbox import PathSandboxError, resolve_safe


@dataclass(frozen=True)
class EvalResult:
    """单次评价结果。"""

    passed: bool
    reason: str
    rule: str = "tool_ok"
    evidence: str = ""

    def as_dict(self) -> dict[str, Any]:
        """转为可写入 state 的字典。"""
        return {
            "passed": bool(self.passed),
            "reason": str(self.reason),
            "rule": str(self.rule),
            "evidence": str(self.evidence),
        }


# 纯读 / 只查：V7 默认只做契约层 tool_ok（不做 file_* / shell 等重规则）
LIGHT_READ_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "grep",
        "list_dir",
        "semantic_search",
        "explore_codebase",
        "echo",
        "add",
        "mcp_tool_schema",
    }
)

# 写改 / 执行：默认可走重规则（exit_code、文件存在/包含等）
HEAVY_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "str_replace",
        "run_shell",
        "mcp_call",
        "mcp_call_many",
    }
)

# 重规则：除 tool_ok 外的业务验收类型
HEAVY_ACCEPTANCE_TYPES: frozenset[str] = frozenset(
    {
        "shell_exit_zero",
        "file_exists",
        "file_contains",
        "llm_judge",
    }
)


def is_light_read_tool(tool_name: str) -> bool:
    """是否纯读类工具（V7 轻验）。"""
    return (tool_name or "").strip() in LIGHT_READ_TOOLS


def is_heavy_acceptance(acceptance: dict[str, Any] | None) -> bool:
    """acceptance 是否属于重规则（非单纯 tool_ok）。"""
    rule = str((acceptance or {}).get("type") or "tool_ok").strip().lower()
    return rule in HEAVY_ACCEPTANCE_TYPES


def default_acceptance_for_tool(tool_name: str) -> dict[str, Any]:
    """按工具名给出默认验收条件。"""
    name = (tool_name or "").strip()
    if name == "run_shell":
        return {"type": "shell_exit_zero"}
    return {"type": "tool_ok"}


def acceptance_for_step(
    plan: Plan,
    *,
    tool_name: str,
    plan_acceptance: Sequence[dict[str, Any]] | None = None,
    light_read_gate: bool = True,
) -> dict[str, Any]:
    """
    取当前步的 acceptance；缺失则按工具名默认。

    ``plan_acceptance`` 与 steps 等长时优先用当前 index 对应项。
    ``light_read_gate``：纯读工具强制降为 ``tool_ok``（忽略步上挂的重规则）。
    """
    acc_list = list(plan_acceptance or [])
    idx = int(plan.step_index)
    if (
        not plan.skipped
        and acc_list
        and 0 <= idx < len(acc_list)
        and isinstance(acc_list[idx], dict)
        and acc_list[idx].get("type")
    ):
        acc = dict(acc_list[idx])
    else:
        acc = default_acceptance_for_tool(tool_name)

    # 纯读默认轻验；显式 llm_judge 不降级（V8）
    if (
        light_read_gate
        and is_light_read_tool(tool_name)
        and str(acc.get("type") or "").strip().lower() != "llm_judge"
    ):
        return {"type": "tool_ok"}
    return acc


def _parse_exit_code(content: str) -> int | None:
    """从 run_shell 类输出中解析 exit_code。"""
    text = content or ""
    m = re.search(r"exit_code\s*[:=]\s*(-?\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    for line in text.splitlines()[:8]:
        if "exit_code" in line.lower():
            m2 = re.search(r"(-?\d+)", line)
            if m2:
                return int(m2.group(1))
    return None


def evaluate_tool_result(
    *,
    tool_name: str,
    content: str,
    acceptance: dict[str, Any] | None = None,
    workspace_root: Path | None = None,
    llm: BaseChatModel | None = None,
    llm_judge_enabled: bool = False,
    step_hint: str = "",
) -> EvalResult:
    """
    对单次工具结果做规则评价。

    先过工具契约（非 error:）；再按 acceptance.type 做业务检查。
    ``llm_judge``：仅当类型匹配且 ``llm_judge_enabled`` 且传入 ``llm`` 时调模型。
    """
    name = (tool_name or "").strip()
    text = str(content if content is not None else "")
    acc = dict(acceptance or default_acceptance_for_tool(name))
    rule = str(acc.get("type") or "tool_ok").strip().lower()

    if name == "terminate":
        return EvalResult(True, "terminate skipped", rule="terminate")

    if not tool_result_is_success(name, text):
        return EvalResult(
            False,
            f"tool contract failed: {name}",
            rule="tool_ok",
            evidence=text[:200],
        )

    if rule in {"tool_ok", "ok"}:
        return EvalResult(True, "tool_ok", rule="tool_ok", evidence=text[:120])

    if rule == "llm_judge":
        if not llm_judge_enabled:
            return EvalResult(
                False,
                "llm_judge disabled (PLAN_EVAL_LLM_JUDGE_ENABLED=false)",
                rule=rule,
            )
        if llm is None:
            return EvalResult(False, "llm_judge enabled but no llm provided", rule=rule)
        from app.evaluation.llm_judge import run_llm_judge

        return run_llm_judge(
            llm=llm,
            tool_name=name,
            content=text,
            criteria=str(acc.get("criteria") or acc.get("text") or ""),
            step_hint=step_hint,
        )

    if rule == "shell_exit_zero":
        code = _parse_exit_code(text)
        if code is None:
            return EvalResult(
                True,
                "shell_exit_zero: no exit_code field; tool_ok assumed",
                rule=rule,
                evidence=text[:120],
            )
        if code == 0:
            return EvalResult(True, "exit_code=0", rule=rule, evidence=f"exit_code={code}")
        return EvalResult(
            False,
            f"exit_code={code} (want 0)",
            rule=rule,
            evidence=text[:200],
        )

    if rule == "file_exists":
        path = str(acc.get("path") or "").strip()
        if not path:
            return EvalResult(False, "file_exists missing path", rule=rule)
        try:
            root = workspace_root
            if root is None:
                from app.tools.path_sandbox import get_workspace_root

                root = get_workspace_root()
            resolved = resolve_safe(path, root=root)
            ok = resolved.is_file()
            return EvalResult(
                ok,
                "file exists" if ok else f"file missing: {path}",
                rule=rule,
                evidence=str(resolved),
            )
        except PathSandboxError as exc:
            return EvalResult(False, f"path error: {exc}", rule=rule)

    if rule == "file_contains":
        path = str(acc.get("path") or "").strip()
        needle = str(acc.get("text") or "")
        if not path:
            return EvalResult(False, "file_contains missing path", rule=rule)
        try:
            root = workspace_root
            if root is None:
                from app.tools.path_sandbox import get_workspace_root

                root = get_workspace_root()
            resolved = resolve_safe(path, root=root)
            if not resolved.is_file():
                return EvalResult(False, f"file missing: {path}", rule=rule)
            body = resolved.read_text(encoding="utf-8", errors="replace")
            ok = needle in body
            return EvalResult(
                ok,
                "text found" if ok else f"text not found in {path}",
                rule=rule,
                evidence=needle[:80],
            )
        except PathSandboxError as exc:
            return EvalResult(False, f"path error: {exc}", rule=rule)
        except OSError as exc:
            return EvalResult(False, f"read error: {exc}", rule=rule)

    return EvalResult(False, f"unknown acceptance type: {rule}", rule=rule)


def evaluate_tool_batch(
    plan: Plan,
    tool_results: Sequence[Any],
    *,
    plan_acceptance: Sequence[dict[str, Any]] | None = None,
    workspace_root: Path | None = None,
    light_read_gate: bool = True,
    llm: BaseChatModel | None = None,
    llm_judge_enabled: bool = False,
) -> list[tuple[str, str, EvalResult]]:
    """
    对本轮工具结果逐个评价（跳过 terminate）。

    ``light_read_gate``：纯读工具只做 tool_ok（V7 效率门控）。
    ``llm_judge_enabled`` + ``llm``：供 acceptance.type=llm_judge（V8）。
    返回 ``(name, content, EvalResult)`` 列表。
    """
    from app.plan.models import iter_tool_results

    out: list[tuple[str, str, EvalResult]] = []
    hint = ""
    if not plan.skipped and plan.steps and 0 <= int(plan.step_index) < len(plan.steps):
        hint = str(plan.steps[int(plan.step_index)])
    for name, content in iter_tool_results(tool_results):
        if (name or "").strip() == "terminate":
            continue
        acc = acceptance_for_step(
            plan,
            tool_name=name,
            plan_acceptance=plan_acceptance,
            light_read_gate=light_read_gate,
        )
        er = evaluate_tool_result(
            tool_name=name,
            content=content,
            acceptance=acc,
            workspace_root=workspace_root,
            llm=llm,
            llm_judge_enabled=llm_judge_enabled,
            step_hint=hint,
        )
        out.append((name, content, er))
    return out
