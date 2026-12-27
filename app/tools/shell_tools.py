"""CA-2 / S1-T2：工作区内受控执行 shell 命令（底层已收口至 ``app.execution`` 统一执行器）。

- ``execute_shell_controlled``：结构化结果（兼容既有调用方，底层走 ``execute_command``）
- ``run_shell_safe``：同一执行内核，返回多行文本（供 Agent 工具）
- 环境变量默认经白名单裁剪，执行前强制过统一授权门禁与路径沙箱
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from app.config import Settings, get_settings
from app.execution import (
    CommandExecutor,
    ExecutionLimits,
    ExecutionRequest,
    execute_command,
)
from app.hitl.unified_policy import ActionSource, ApprovalStore


def _timeout_sec(settings: Settings | None, override: float | None) -> float:
    """解析 shell 超时秒数（下限 0.1）。"""
    if override is not None:
        return max(0.1, float(override))
    s = settings or get_settings()
    return max(0.1, float(getattr(s, "shell_timeout_sec", 60.0) or 60.0))


def _max_output_chars(settings: Settings | None, override: int | None) -> int:
    """解析 stdout/stderr 字符上限。"""
    if override is not None:
        return max(256, int(override))
    s = settings or get_settings()
    return max(256, int(getattr(s, "shell_max_output_chars", 80_000) or 80_000))


@dataclass
class ShellExecResult:
    """受控 shell 一次执行的结构化结果（保留既有字段并透出统一执行器元数据）。"""

    ok: bool
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    cwd: str
    command: str
    error: str | None = None
    backend: str = "local"
    exit_reason: str = ""
    affected_files: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    policy_source: str = ""


def execute_shell_controlled(
    command: str,
    *,
    working_directory: str = ".",
    root: Path | None = None,
    settings: Settings | None = None,
    timeout_sec: float | None = None,
    max_output_chars: int | None = None,
    env_allowlist: tuple[str, ...] | None = None,
    source: ActionSource = ActionSource.SHELL,
    task_id: str = "",
    run_id: str = "",
    grant_id: str | None = None,
    skip_policy_check: bool = False,
    backend: str | None = None,
    executor: CommandExecutor | None = None,
    approval_store: ApprovalStore | None = None,
) -> ShellExecResult:
    """
    通过统一命令执行器（``app.execution.execute_command``）在沙箱 cwd 下执行 command。

    未授权、空命令或目录非法时返回 ``ok=False`` 且绝不启动子进程。
    """
    s = settings or get_settings()
    limits = ExecutionLimits(
        timeout_sec=_timeout_sec(s, timeout_sec),
        max_output_chars=_max_output_chars(s, max_output_chars),
    )
    req = ExecutionRequest(
        command=command,
        working_directory=working_directory or ".",
        workspace_root=root,
        env_allowlist=env_allowlist,
        limits=limits,
        source=source,
        task_id=task_id,
        run_id=run_id,
        grant_id=grant_id,
        skip_policy_check=skip_policy_check,
    )
    res = execute_command(
        req,
        backend=backend,
        executor=executor,
        settings=s,
        approval_store=approval_store,
    )
    return ShellExecResult(
        ok=res.ok,
        exit_code=res.exit_code,
        timed_out=res.timed_out,
        stdout=res.stdout,
        stderr=res.stderr,
        cwd=res.cwd,
        command=res.command,
        error=res.error,
        backend=res.backend,
        exit_reason=res.exit_reason.value,
        affected_files=list(res.affected_files),
        events=[e.to_dict() for e in res.events],
        policy_source=res.policy_source,
    )


def run_shell_safe(
    command: str,
    *,
    working_directory: str = ".",
    root: Path | None = None,
    settings: Settings | None = None,
    timeout_sec: float | None = None,
    max_output_chars: int | None = None,
    skip_policy_check: bool = False,
) -> str:
    """
    在沙箱 cwd 下执行 command；返回多行文本（供 Agent 工具阅读）。

    首行 ok 或 error:；成功时附带 exit_code / timed_out / stdout / stderr 段。
    """
    report = execute_shell_controlled(
        command,
        working_directory=working_directory,
        root=root,
        settings=settings,
        timeout_sec=timeout_sec,
        max_output_chars=max_output_chars,
        source=ActionSource.AGENT_TOOL,
        skip_policy_check=skip_policy_check,
    )
    if not report.ok:
        return f"error: {report.error}"

    return "\n".join(
        [
            f"ok exit_code={report.exit_code} timed_out={str(report.timed_out).lower()} "
            f"cwd={report.cwd} command={report.command!r}",
            "--- stdout ---",
            report.stdout if report.stdout else "(empty)",
            "--- stderr ---",
            report.stderr if report.stderr else "(empty)",
        ]
    )


@tool
def run_shell(command: str, working_directory: str = ".") -> str:
    """Run a shell command inside the workspace (controlled: timeout + captured output).

    Args:
        command: Shell command string (e.g. ``python -m pytest tests/test_fs_write.py -q``).
        working_directory: Relative directory under workspace root (default ``.``).
    """
    return run_shell_safe(command, working_directory=working_directory)
