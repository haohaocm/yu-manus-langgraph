"""
S1-T2 / S1-T4（EXEC-API & EXEC-CANCEL）：本机受控执行器 ``LocalExecutor``。

继承 ``CommandExecutor`` 统一授权、目录沙箱、环境白名单与受影响文件统计，
通过 ``run_managed_process`` 实现双线程并行消费 ``stdout`` / ``stderr``、
分段限量保留尾部以及按 ``run_id`` 取消整棵进程树。
"""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.execution.process_runtime import run_managed_process
from app.execution.types import (
    CommandExecutor,
    ExecutionLimits,
    ExecutionRequest,
    RawProcessOutcome,
)


class LocalExecutor(CommandExecutor):
    """本机受控命令执行器（白名单环境、分段限量输出、超时与按 run_id 进程树取消）。"""

    backend_name: str = "local"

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
        """在宿主受控 cwd 下并行消费输出执行命令，并支持按 ``run_id`` 取消进程树。"""
        _ = (workspace_root, rel_cwd, settings)
        managed = run_managed_process(
            command,
            shell=True,
            cwd=resolved_cwd,
            env=env,
            timeout_sec=limits.timeout_sec,
            max_output_chars=limits.max_output_chars,
            run_id=request.run_id,
        )
        return RawProcessOutcome(
            ok=managed.ok,
            exit_code=managed.exit_code,
            exit_reason=managed.exit_reason,
            timed_out=managed.timed_out,
            stdout=managed.stdout,
            stderr=managed.stderr,
            error=managed.error,
            truncated=managed.truncated,
        )
