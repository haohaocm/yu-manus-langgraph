"""
S1-T2（EXEC-API）：命令执行器统一类型、环境白名单与模板基类。

所有命令执行后端（LocalExecutor / IsolatedExecutor）共用同一输入 ``ExecutionRequest``
与同一输出 ``ExecutionResult``（含结构化事件流 ``events``、退出原因 ``exit_reason``
与受影响文件清单 ``affected_files``），并在启动子进程前统一完成：
1. 空命令检查
2. S1-T0 统一策略授权（未授权绝不启动进程）
3. 工作区沙箱目录校验（``resolve_safe`` + 存在性与目录校验）
4. 环境变量白名单裁剪（默认剥离宿主密钥变量）
"""

from __future__ import annotations

import hashlib
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from app.config import Settings, get_settings
from app.hitl.unified_policy import (
    ActionSource,
    ApprovalStore,
    PolicyDecision,
    describe_shell_action,
    evaluate_action,
    get_approval_store,
)
from app.tools.path_lock import locked_shell
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe

# 计算命令受影响文件时忽略的缓存与运行产物目录
_SNAPSHOT_IGNORE_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)
_SNAPSHOT_IGNORE_PREFIXES = (
    "artifacts/event_logs/",
    "artifacts/checkpoints/",
    "artifacts/search_index/",
    "artifacts/review/",
)


def snapshot_workspace_files(workspace_root: Path) -> dict[str, str]:
    """
    扫描工作区常规文件并返回 ``{相对POSIX路径: sha256前16位}`` 快照。

    内置在执行层以避免反向依赖评估层，并跳过常见缓存与日志目录。
    """
    root = workspace_root.resolve()
    if not root.is_dir():
        return {}
    digests: dict[str, str] = {}
    for cur_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SNAPSHOT_IGNORE_DIRS]
        cur_path = Path(cur_dir)
        for fname in filenames:
            fp = cur_path / fname
            try:
                rel = fp.relative_to(root).as_posix()
            except ValueError:
                continue
            if any(rel.startswith(p) for p in _SNAPSHOT_IGNORE_PREFIXES):
                continue
            try:
                data = fp.read_bytes()
            except OSError:
                continue
            digests[rel] = hashlib.sha256(data).hexdigest()[:16]
    return digests


def diff_workspace_files(
    before: Mapping[str, str],
    after: Mapping[str, str],
) -> list[str]:
    """对比执行前后工作区快照，返回新增、修改或删除的相对 POSIX 路径排序清单。"""
    changed: list[str] = []
    for path in sorted(set(before.keys()) | set(after.keys())):
        if before.get(path) != after.get(path):
            changed.append(path)
    return changed


class ExitReason(str, Enum):
    """跨后端统一的命令退出原因枚举。"""

    COMPLETED = "completed"
    NONZERO_EXIT = "nonzero_exit"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INVALID_CWD = "invalid_cwd"
    INVALID_COMMAND = "invalid_command"
    UNAUTHORIZED = "unauthorized"
    RUNTIME_UNAVAILABLE = "runtime_unavailable"
    LAUNCH_ERROR = "launch_error"


@dataclass(frozen=True)
class ExecutionEvent:
    """命令执行过程中的单条结构化事件（started / stdout / stderr / finished / error / denied）。"""

    kind: str
    text: str = ""
    ts: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为可 JSON 序列化字典，供 HTTP 响应、日志与测试断言。"""
        return {
            "kind": self.kind,
            "text": self.text,
            "ts": self.ts,
            "meta": dict(self.meta),
        }


@dataclass(frozen=True)
class ExecutionLimits:
    """命令执行限额（超时、输出字符上限及预留的容器 CPU/内存上限）。"""

    timeout_sec: float = 60.0
    max_output_chars: int = 80_000
    cpu_limit: float | None = None
    memory_mb: int | None = None


@dataclass(frozen=True)
class ExecutionRequest:
    """跨后端统一的命令执行输入。"""

    command: str
    working_directory: str = "."
    workspace_root: Path | None = None
    env_allowlist: tuple[str, ...] | None = None
    extra_env: dict[str, str] = field(default_factory=dict)
    limits: ExecutionLimits | None = None
    source: ActionSource = ActionSource.SHELL
    task_id: str = ""
    run_id: str = ""
    grant_id: str | None = None
    skip_policy_check: bool = False
    track_affected_files: bool = True


@dataclass
class ExecutionResult:
    """跨后端统一的命令执行输出（两种后端保证返回完全相同的字段集合）。"""

    ok: bool
    backend: str
    exit_code: int
    exit_reason: ExitReason
    timed_out: bool
    stdout: str
    stderr: str
    cwd: str
    command: str
    events: list[ExecutionEvent] = field(default_factory=list)
    affected_files: list[str] = field(default_factory=list)
    truncated: bool = False
    duration_ms: int = 0
    policy_source: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """转为规范字典，便于 API 返回与跨后端契约字段对比。"""
        return {
            "ok": self.ok,
            "backend": self.backend,
            "exit_code": self.exit_code,
            "exit_reason": self.exit_reason.value,
            "timed_out": self.timed_out,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "cwd": self.cwd,
            "command": self.command,
            "events": [e.to_dict() for e in self.events],
            "affected_files": list(self.affected_files),
            "truncated": self.truncated,
            "duration_ms": self.duration_ms,
            "policy_source": self.policy_source,
            "error": self.error,
        }


@dataclass(frozen=True)
class RawProcessOutcome:
    """具体执行后端返回的底层进程结果（交由基类统一截断、拼事件流与算受影响文件）。"""

    ok: bool
    exit_code: int
    exit_reason: ExitReason
    timed_out: bool
    stdout: str
    stderr: str
    error: str | None = None
    affected_files_override: list[str] | None = None
    truncated: bool = False


# 跨平台运行 python / pytest / 基础 shell 工具所需的最小环境变量白名单（不含任何 API Key/密钥）
DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "VIRTUAL_ENV",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "PYTHONPATH",
)


def parse_env_allowlist(
    override: tuple[str, ...] | None = None,
    *,
    settings: Settings | None = None,
) -> tuple[str, ...]:
    """
    解析生效的环境变量白名单。

    - 若调用方显式传入 ``override``：严格仅使用该白名单（不自动合并额外变量）；
    - 否则采用 ``DEFAULT_ENV_ALLOWLIST`` 并附加 ``Settings.execution_env_allowlist`` 中声明的变量名。
    """
    if override is not None:
        return tuple(k.strip() for k in override if str(k).strip())
    s = settings or get_settings()
    extra_raw = getattr(s, "execution_env_allowlist", "") or ""
    extra = [item.strip() for item in str(extra_raw).split(",") if item.strip()]
    seen: list[str] = list(DEFAULT_ENV_ALLOWLIST)
    seen_upper = {k.upper() for k in seen}
    for name in extra:
        if name.upper() not in seen_upper:
            seen.append(name)
            seen_upper.add(name.upper())
    return tuple(seen)


def build_sanitized_env(
    env_allowlist: tuple[str, ...] | None = None,
    extra_env: Mapping[str, str] | None = None,
    *,
    base_env: Mapping[str, str] | None = None,
    settings: Settings | None = None,
) -> dict[str, str]:
    """
    按白名单从宿主环境裁剪子进程环境变量，剥离未授权的敏感密钥变量。

    在 Windows 上按大小写不敏感匹配宿主键名，并始终保证 ``PYTHONIOENCODING=utf-8``（未显式覆盖时）。
    """
    source = dict(os.environ if base_env is None else base_env)
    allow = parse_env_allowlist(env_allowlist, settings=settings)
    allow_upper = {k.upper() for k in allow}

    sanitized: dict[str, str] = {}
    for k, v in source.items():
        if k.upper() in allow_upper:
            sanitized[k] = str(v)

    if extra_env:
        for k, v in extra_env.items():
            if str(k).strip():
                sanitized[str(k)] = str(v)

    if not any(k.upper() == "PYTHONIOENCODING" for k in sanitized):
        sanitized["PYTHONIOENCODING"] = "utf-8"
    return sanitized


def resolve_limits(
    limits: ExecutionLimits | None,
    *,
    settings: Settings | None = None,
) -> ExecutionLimits:
    """将可选限额与 Settings 默认值合并并应用安全下限。"""
    s = settings or get_settings()
    if limits is not None:
        return ExecutionLimits(
            timeout_sec=max(0.1, float(limits.timeout_sec)),
            max_output_chars=max(256, int(limits.max_output_chars)),
            cpu_limit=limits.cpu_limit,
            memory_mb=limits.memory_mb,
        )
    return ExecutionLimits(
        timeout_sec=max(0.1, float(getattr(s, "shell_timeout_sec", 60.0) or 60.0)),
        max_output_chars=max(256, int(getattr(s, "shell_max_output_chars", 80_000) or 80_000)),
    )


def clip_output(text: str, limit: int) -> tuple[str, bool]:
    """按字符上限截断输出并标注截断提示；返回 ``(文本, 是否截断)``。"""
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n... truncated, max_chars={limit}", True


class CommandExecutor(ABC):
    """
    命令执行器统一抽象基类（模板方法模式）。

    基类负责：
    - 空命令拦截
    - S1-T0 统一策略授权（未授权直接拒绝且 0 次进程启动）
    - ``resolve_safe`` 目录边界与存在性校验
    - 环境变量白名单裁剪与执行前后工作区受影响文件统计
    - 统一事件流与输出字段组装

    子类只需实现 ``backend_name`` 与 ``_run_process``。
    """

    backend_name: str = "unknown"

    def execute(
        self,
        request: ExecutionRequest,
        *,
        settings: Settings | None = None,
        approval_store: ApprovalStore | None = None,
    ) -> ExecutionResult:
        """执行一次受控命令并返回跨后端一致的 ``ExecutionResult``。"""
        t0 = time.monotonic()
        s = settings or get_settings()
        cmd = (request.command or "").strip()
        cwd_arg = (request.working_directory or ".").strip() or "."
        ws_root = (
            request.workspace_root.resolve()
            if request.workspace_root is not None
            else get_workspace_root(s).resolve()
        )
        events: list[ExecutionEvent] = []

        # 1. 空命令直接拦截（不启动进程）
        if not cmd:
            msg = "command is empty"
            events.append(ExecutionEvent(kind="error", text=msg, meta={"reason": ExitReason.INVALID_COMMAND.value}))
            return ExecutionResult(
                ok=False,
                backend=self.backend_name,
                exit_code=-1,
                exit_reason=ExitReason.INVALID_COMMAND,
                timed_out=False,
                stdout="",
                stderr="",
                cwd=cwd_arg,
                command="",
                events=events,
                affected_files=[],
                duration_ms=int((time.monotonic() - t0) * 1000),
                error=msg,
            )

        # 2. 统一授权门禁（S1-T0）：未授权请求绝不启动进程
        policy_source = "policy_skipped_by_caller"
        if not request.skip_policy_check:
            descriptor = describe_shell_action(
                cmd,
                working_directory=cwd_arg,
                source=request.source,
                workspace_root=ws_root,
                task_id=request.task_id,
                run_id=request.run_id,
                settings=s,
            )
            store = approval_store or (get_approval_store() if request.grant_id else None)
            verdict = evaluate_action(
                descriptor,
                settings=s,
                approval_store=store,
                grant_id=request.grant_id,
                consume_grant=True,
            )
            policy_source = verdict.policy_source
            if verdict.decision != PolicyDecision.ALLOW:
                prefix = (
                    f"policy denied ({verdict.policy_source})"
                    if verdict.decision == PolicyDecision.DENY
                    else f"approval required ({verdict.policy_source}; digest={verdict.action_digest[:12]})"
                )
                err_msg = f"{prefix}: {verdict.reason}"
                events.append(
                    ExecutionEvent(
                        kind="denied",
                        text=err_msg,
                        meta={
                            "decision": verdict.decision.value,
                            "policy_source": verdict.policy_source,
                            "action_digest": verdict.action_digest,
                        },
                    )
                )
                return ExecutionResult(
                    ok=False,
                    backend=self.backend_name,
                    exit_code=-1,
                    exit_reason=ExitReason.UNAUTHORIZED,
                    timed_out=False,
                    stdout="",
                    stderr="",
                    cwd=cwd_arg,
                    command=cmd,
                    events=events,
                    affected_files=[],
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    policy_source=policy_source,
                    error=err_msg,
                )

        # 3. 沙箱 cwd 解析与目录存在性校验（不启动进程）
        try:
            resolved_cwd = resolve_safe(cwd_arg, root=ws_root, settings=s)
        except PathSandboxError as exc:
            err_msg = str(exc)
            events.append(ExecutionEvent(kind="error", text=err_msg, meta={"reason": ExitReason.INVALID_CWD.value}))
            return ExecutionResult(
                ok=False,
                backend=self.backend_name,
                exit_code=-1,
                exit_reason=ExitReason.INVALID_CWD,
                timed_out=False,
                stdout="",
                stderr="",
                cwd=cwd_arg,
                command=cmd,
                events=events,
                affected_files=[],
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_source=policy_source,
                error=err_msg,
            )

        with locked_shell(settings=s):
            if not resolved_cwd.exists():
                err_msg = f"working_directory does not exist: {request.working_directory}"
                events.append(ExecutionEvent(kind="error", text=err_msg, meta={"reason": ExitReason.INVALID_CWD.value}))
                return ExecutionResult(
                    ok=False,
                    backend=self.backend_name,
                    exit_code=-1,
                    exit_reason=ExitReason.INVALID_CWD,
                    timed_out=False,
                    stdout="",
                    stderr="",
                    cwd=cwd_arg,
                    command=cmd,
                    events=events,
                    affected_files=[],
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    policy_source=policy_source,
                    error=err_msg,
                )
            if not resolved_cwd.is_dir():
                err_msg = f"working_directory is not a directory: {request.working_directory}"
                events.append(ExecutionEvent(kind="error", text=err_msg, meta={"reason": ExitReason.INVALID_CWD.value}))
                return ExecutionResult(
                    ok=False,
                    backend=self.backend_name,
                    exit_code=-1,
                    exit_reason=ExitReason.INVALID_CWD,
                    timed_out=False,
                    stdout="",
                    stderr="",
                    cwd=cwd_arg,
                    command=cmd,
                    events=events,
                    affected_files=[],
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    policy_source=policy_source,
                    error=err_msg,
                )

            # 4. 构造白名单环境、拍执行前快照并交由后端运行
            limits = resolve_limits(request.limits, settings=s)
            sanitized_env = build_sanitized_env(
                request.env_allowlist,
                request.extra_env,
                settings=s,
            )
            before_snap = (
                snapshot_workspace_files(ws_root) if request.track_affected_files else {}
            )

            events.append(
                ExecutionEvent(
                    kind="started",
                    text=cmd,
                    meta={
                        "backend": self.backend_name,
                        "cwd": cwd_arg,
                        "timeout_sec": limits.timeout_sec,
                    },
                )
            )
            outcome = self._run_process(
                command=cmd,
                resolved_cwd=resolved_cwd,
                workspace_root=ws_root,
                rel_cwd=cwd_arg,
                env=sanitized_env,
                limits=limits,
                request=request,
                settings=s,
            )

            if outcome.affected_files_override is not None:
                affected = sorted(set(outcome.affected_files_override))
            elif request.track_affected_files:
                after_snap = snapshot_workspace_files(ws_root)
                affected = diff_workspace_files(before_snap, after_snap)
            else:
                affected = []

            stdout, out_trunc = clip_output(outcome.stdout, limits.max_output_chars)
            stderr, err_trunc = clip_output(outcome.stderr, limits.max_output_chars)
            truncated = outcome.truncated or out_trunc or err_trunc

            if stdout:
                events.append(ExecutionEvent(kind="stdout", text=stdout))
            if stderr:
                events.append(ExecutionEvent(kind="stderr", text=stderr))

            if outcome.ok:
                events.append(
                    ExecutionEvent(
                        kind="finished",
                        text=outcome.exit_reason.value,
                        meta={
                            "exit_code": outcome.exit_code,
                            "timed_out": outcome.timed_out,
                            "affected_files": affected,
                        },
                    )
                )
            else:
                events.append(
                    ExecutionEvent(
                        kind="error",
                        text=outcome.error or outcome.exit_reason.value,
                        meta={"reason": outcome.exit_reason.value},
                    )
                )

            return ExecutionResult(
                ok=outcome.ok,
                backend=self.backend_name,
                exit_code=outcome.exit_code,
                exit_reason=outcome.exit_reason,
                timed_out=outcome.timed_out,
                stdout=stdout,
                stderr=stderr,
                cwd=cwd_arg,
                command=cmd,
                events=events,
                affected_files=affected,
                truncated=truncated,
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_source=policy_source,
                error=outcome.error,
            )

    @abstractmethod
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
        """由子类实现的实际进程启动与回收逻辑。"""
