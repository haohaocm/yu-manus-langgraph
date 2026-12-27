"""
S1-T2（EXEC-API）：隔离执行器 ``IsolatedExecutor`` 与可插拔隔离后端协议。

设计原则：
1. 与 ``LocalExecutor`` 共享完全一致的 ``ExecutionRequest`` / ``ExecutionResult`` 字段与 ``ExitReason``；
2. 隔离运行时不可用时明确返回 ``ExitReason.RUNTIME_UNAVAILABLE``，**绝不静默降级到宿主机**；
3. 定义 ``IsolatedRunner`` 协议供 ``S1-T3`` 直接挂载真实容器（Docker/OCI）运行时；
   同时内置 ``TempCopyIsolatedRunner``，在独立临时工作副本目录中运行命令并计算受影响文件，
   便于在无容器守护进程的离线测试环境下对拍 ``LocalExecutor`` 与 ``IsolatedExecutor`` 的字段一致性。
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Protocol

from app.config import Settings
from app.execution.process_runtime import run_managed_process
from app.execution.types import (
    CommandExecutor,
    ExecutionLimits,
    ExecutionRequest,
    ExitReason,
    RawProcessOutcome,
    diff_workspace_files,
    snapshot_workspace_files,
)


class IsolatedRunner(Protocol):
    """隔离后端运行时协议（S1-T3 真容器后端与离线对拍后端均实现本协议）。"""

    def is_available(self) -> tuple[bool, str]:
        """探测隔离运行时是否可用，返回 ``(是否可用, 说明)``。"""

    def run_isolated(
        self,
        *,
        command: str,
        workspace_root: Path,
        rel_cwd: str,
        env: dict[str, str],
        limits: ExecutionLimits,
        request: ExecutionRequest,
        settings: Settings,
    ) -> RawProcessOutcome:
        """在隔离环境中执行命令并返回标准 ``RawProcessOutcome``。"""


class UnavailableContainerRunner:
    """默认占位隔离运行时：容器引擎尚未接入或不可用时明确拒绝，绝不回退宿主机。"""

    def __init__(self, reason: str = "isolated container runtime is not configured or unavailable") -> None:
        self._reason = reason

    def is_available(self) -> tuple[bool, str]:
        """恒返回不可用，阻止静默降级。"""
        return False, self._reason

    def run_isolated(
        self,
        *,
        command: str,
        workspace_root: Path,
        rel_cwd: str,
        env: dict[str, str],
        limits: ExecutionLimits,
        request: ExecutionRequest,
        settings: Settings,
    ) -> RawProcessOutcome:
        """返回明确的 RUNTIME_UNAVAILABLE 错误（不启动任何进程）。"""
        _ = (command, workspace_root, rel_cwd, env, limits, request, settings)
        return RawProcessOutcome(
            ok=False,
            exit_code=-1,
            exit_reason=ExitReason.RUNTIME_UNAVAILABLE,
            timed_out=False,
            stdout="",
            stderr="",
            error=f"{self._reason}; refusing to fall back to host executor",
            affected_files_override=[],
        )


class TempCopyIsolatedRunner:
    """
    独立临时工作副本执行器（用于 S1-T2 跨后端契约对拍与无容器离线测试）。

    将 ``workspace_root`` 复制到独立临时目录中运行命令（不污染原宿工作区），
    统计临时副本前后的受影响文件清单，返回与 ``LocalExecutor`` 完全一致的退出原因与字段。
    """

    def is_available(self) -> tuple[bool, str]:
        """临时目录副本模式离线恒可用。"""
        return True, "temp_copy_isolated_ready"

    def run_isolated(
        self,
        *,
        command: str,
        workspace_root: Path,
        rel_cwd: str,
        env: dict[str, str],
        limits: ExecutionLimits,
        request: ExecutionRequest,
        settings: Settings,
    ) -> RawProcessOutcome:
        """在独立临时副本中运行命令，原工作区零改动并返回受影响文件清单。"""
        _ = (request, settings)
        with tempfile.TemporaryDirectory(prefix="manus_iso_") as tmp_dir:
            copy_root = Path(tmp_dir) / "ws"
            shutil.copytree(
                workspace_root,
                copy_root,
                ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "node_modules"),
            )
            before_snap = snapshot_workspace_files(copy_root)
            rel = (rel_cwd or ".").replace("\\", "/").strip()
            target_cwd = copy_root if rel in {"", "."} else (copy_root / rel).resolve()
            managed = run_managed_process(
                command,
                shell=True,
                cwd=target_cwd,
                env=env,
                timeout_sec=limits.timeout_sec,
                max_output_chars=limits.max_output_chars,
                run_id=request.run_id,
            )
            after_snap = snapshot_workspace_files(copy_root)
            affected = diff_workspace_files(before_snap, after_snap)
            return RawProcessOutcome(
                ok=managed.ok,
                exit_code=managed.exit_code,
                exit_reason=managed.exit_reason,
                timed_out=managed.timed_out,
                stdout=managed.stdout,
                stderr=managed.stderr,
                error=managed.error,
                affected_files_override=affected,
                truncated=managed.truncated,
            )


class IsolatedExecutor(CommandExecutor):
    """隔离命令执行器：委托给可插拔 ``IsolatedRunner``，不可用时明确失败而不回退宿主。"""

    backend_name: str = "isolated"

    def __init__(self, runner: IsolatedRunner | None = None) -> None:
        self._runner: IsolatedRunner = runner or UnavailableContainerRunner()

    def _run_process(
        self,
        *,
        command: str,
        resolved_cwd: Path,
        workspace_root: Path,
        rel_cwd: str,
        env: dict[str, str],
        limits: ExecutionLimits,
        request: ExecutionRequest,
        settings: Settings,
    ) -> RawProcessOutcome:
        """先探活隔离运行时，不可用返回 RUNTIME_UNAVAILABLE，可用则委托隔离执行。"""
        available, reason = self._runner.is_available()
        if not available:
            return RawProcessOutcome(
                ok=False,
                exit_code=-1,
                exit_reason=ExitReason.RUNTIME_UNAVAILABLE,
                timed_out=False,
                stdout="",
                stderr="",
                error=f"{reason}; refusing to fall back to host executor",
                affected_files_override=[],
            )
        rel_norm = (
            resolved_cwd.resolve().relative_to(workspace_root.resolve()).as_posix()
        )
        return self._runner.run_isolated(
            command=command,
            workspace_root=workspace_root,
            rel_cwd=rel_norm or ".",
            env=env,
            limits=limits,
            request=request,
            settings=settings,
        )
