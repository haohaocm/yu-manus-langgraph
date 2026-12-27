"""
S1-T2（EXEC-API）：统一命令执行调度入口与后端工厂。

Agent ``run_shell``、HITL 批准后执行以及前端工作区 ``POST /workspace/shell``
均通过本模块的 ``execute_command`` 调用选定的执行器后端（``local`` / ``isolated``）。
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.execution.docker_runner import DockerSandboxRunner
from app.execution.isolated import IsolatedExecutor, IsolatedRunner
from app.execution.local import LocalExecutor
from app.execution.types import CommandExecutor, ExecutionRequest, ExecutionResult
from app.hitl.unified_policy import ApprovalStore


def get_executor(
    backend: str | None = None,
    *,
    settings: Settings | None = None,
    isolated_runner: IsolatedRunner | None = None,
) -> CommandExecutor:
    """
    按名称或配置构造命令执行器实例（支持 ``local`` 与 ``isolated``）。

    ``isolated`` 默认挂载 ``DockerSandboxRunner``（非特权断网临时容器）；
    容器服务停用或不可用时明确返回 ``RUNTIME_UNAVAILABLE``，绝不回退宿主。
    未知后端名直接抛 ``ValueError``，避免静默回退到意外后端。
    """
    s = settings or get_settings()
    name = (
        backend if backend is not None else getattr(s, "execution_backend", "local")
    ).strip().lower()
    if name == "local":
        return LocalExecutor()
    if name == "isolated":
        runner = isolated_runner if isolated_runner is not None else DockerSandboxRunner(settings=s)
        return IsolatedExecutor(runner=runner)
    raise ValueError(
        f"unknown execution backend: {name!r} (expected 'local' or 'isolated')"
    )


def execute_command(
    request: ExecutionRequest,
    *,
    backend: str | None = None,
    executor: CommandExecutor | None = None,
    settings: Settings | None = None,
    approval_store: ApprovalStore | None = None,
    isolated_runner: IsolatedRunner | None = None,
) -> ExecutionResult:
    """
    全系统统一命令执行入口。

    优先使用显式传入的 ``executor``，否则按 ``backend`` / ``Settings.execution_backend``
    构造执行器；执行前自动完成 S1-T0 授权、目录边界、环境白名单与受影响文件统计。
    """
    s = settings or get_settings()
    ex = executor or get_executor(
        backend, settings=s, isolated_runner=isolated_runner
    )
    return ex.execute(request, settings=s, approval_store=approval_store)
