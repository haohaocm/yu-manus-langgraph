"""CA-2：工作区内受控执行 shell 命令（纯函数 + Agent @tool）。

- ``execute_shell_controlled``：结构化结果（供 HTTP / 内部复用）
- ``run_shell_safe``：同一执行内核，返回多行文本（供 Agent 工具）
- cwd 经 ``resolve_safe``；超时与输出截断读 Settings
- 命令黑名单由 HITL policy / HTTP 层拦截（本模块不重复黑名单）
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from langchain_core.tools import tool

from app.config import Settings, get_settings
from app.tools.path_lock import locked_shell
from app.tools.path_sandbox import PathSandboxError, resolve_safe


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


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """超长则截断并标注；返回 (文本, 是否截断)。"""
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n... truncated, max_chars={limit}", True


@dataclass
class ShellExecResult:
    """受控 shell 一次执行的结构化结果。"""

    ok: bool
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    cwd: str
    command: str
    error: str | None = None


def execute_shell_controlled(
    command: str,
    *,
    working_directory: str = ".",
    root: Path | None = None,
    settings: Settings | None = None,
    timeout_sec: float | None = None,
    max_output_chars: int | None = None,
) -> ShellExecResult:
    """
    在沙箱 cwd 下执行 command（shell=True），返回结构化结果。

    沙箱失败或空命令时 ok=False 且填写 error；不抛给调用方业务异常（除未预期）。
    """
    cmd = (command or "").strip()
    cwd_arg = working_directory or "."
    if not cmd:
        return ShellExecResult(
            ok=False,
            exit_code=-1,
            timed_out=False,
            stdout="",
            stderr="",
            cwd=cwd_arg,
            command="",
            error="command is empty",
        )

    try:
        cwd = resolve_safe(cwd_arg, root=root, settings=settings)
    except PathSandboxError as exc:
        return ShellExecResult(
            ok=False,
            exit_code=-1,
            timed_out=False,
            stdout="",
            stderr="",
            cwd=cwd_arg,
            command=cmd,
            error=str(exc),
        )

    with locked_shell(settings=settings):
        if not cwd.exists():
            return ShellExecResult(
                ok=False,
                exit_code=-1,
                timed_out=False,
                stdout="",
                stderr="",
                cwd=cwd_arg,
                command=cmd,
                error=f"working_directory does not exist: {working_directory}",
            )
        if not cwd.is_dir():
            return ShellExecResult(
                ok=False,
                exit_code=-1,
                timed_out=False,
                stdout="",
                stderr="",
                cwd=cwd_arg,
                command=cmd,
                error=f"working_directory is not a directory: {working_directory}",
            )

        timeout = _timeout_sec(settings, timeout_sec)
        out_limit = _max_output_chars(settings, max_output_chars)
        timed_out = False
        exit_code = -1
        stdout = ""
        stderr = ""

        try:
            completed = subprocess.run(
                cmd,
                shell=True,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            exit_code = int(completed.returncode)
            stdout = completed.stdout or ""
            stderr = completed.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = -1
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else (
                exc.stdout.decode("utf-8", errors="replace") if exc.stdout else ""
            )
            stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else (
                exc.stderr.decode("utf-8", errors="replace") if exc.stderr else ""
            )
            stderr = (stderr + f"\n[timed out after {timeout}s]").strip()
        except OSError as exc:
            return ShellExecResult(
                ok=False,
                exit_code=-1,
                timed_out=False,
                stdout="",
                stderr="",
                cwd=cwd_arg,
                command=cmd,
                error=f"cannot run command: {exc}",
            )

        stdout, _ = _clip(stdout, out_limit)
        stderr, _ = _clip(stderr, out_limit)
        return ShellExecResult(
            ok=True,
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout,
            stderr=stderr,
            cwd=cwd_arg,
            command=cmd,
            error=None,
        )


def run_shell_safe(
    command: str,
    *,
    working_directory: str = ".",
    root: Path | None = None,
    settings: Settings | None = None,
    timeout_sec: float | None = None,
    max_output_chars: int | None = None,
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
