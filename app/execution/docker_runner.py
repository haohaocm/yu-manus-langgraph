"""
S1-T3（SANDBOX）：基于非特权临时容器（Docker/OCI）的隔离执行后端。

安全边界设计：
1. **独立工作副本**：每次执行前将工作区复制到独立临时目录，复制阶段复用 S1-T1
   ``is_path_blocked_for_channel`` 跳过 ``.env`` / ``.ssh`` / ``*.pem`` / ``*.key`` 等敏感文件，
   原工作区与宿主机其他目录绝不挂载进容器。
2. **默认断网与非特权**：固定 ``--network=none``（可配但默认断网）、非特权用户（拒绝 root/0）、
   ``--cap-drop=ALL``、``--security-opt=no-new-privileges:true``、``--read-only`` 根文件系统。
3. **资源与环境变量限制**：强制 ``--cpus`` / ``--memory`` / ``--memory-swap`` / ``--pids-limit``，
   过滤一切宿主机敏感密钥变量与宿主 OS 路径变量后仅注入安全白名单环境变量。
4. **不可用绝不回退宿主**：Docker CLI 缺失或守护进程停用时，``is_available()`` 返回明确原因，
   由 ``IsolatedExecutor`` 直接返回 ``ExitReason.RUNTIME_UNAVAILABLE``，宿主机业务命令启动次数为 0。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from app.config import Settings, get_settings
from app.execution.process_runtime import run_managed_process
from app.execution.types import (
    ExecutionLimits,
    ExecutionRequest,
    ExitReason,
    RawProcessOutcome,
    diff_workspace_files,
    snapshot_workspace_files,
)
from app.security.privacy_filter import PrivacyChannel, is_path_blocked_for_channel

# 拷贝独立工作副本时跳过的噪音/大体积目录
_COPY_IGNORE_DIRS = frozenset(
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

# 宿主 OS 专属路径类变量，不透传进 Linux 容器以免破坏容器内部 PATH / HOME
_HOST_OS_ENV_SKIP = frozenset(
    {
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
        "VIRTUAL_ENV",
    }
)

# 环境变量名包含以下敏感词段时，二次兜底阻止注入容器
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL|AUTH)",
    re.I,
)


@dataclass(frozen=True)
class ContainerSandboxSpec:
    """单次非特权临时容器运行的完整安全规格。"""

    docker_binary: str = "docker"
    image: str = "yu-manus-sandbox:latest"
    network_mode: str = "none"
    cpus: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 128
    user: str = "65532:65532"
    read_only_rootfs: bool = True
    tmpfs_mb: int = 64
    container_workspace: str = "/workspace"

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        limits: ExecutionLimits | None = None,
    ) -> "ContainerSandboxSpec":
        """从 Settings 与本次 ExecutionLimits 构造经过安全约束校验的容器规格。"""
        s = settings or get_settings()
        cpus = (
            float(limits.cpu_limit)
            if (limits is not None and limits.cpu_limit is not None)
            else float(getattr(s, "sandbox_cpus", 1.0) or 1.0)
        )
        mem = (
            int(limits.memory_mb)
            if (limits is not None and limits.memory_mb is not None)
            else int(getattr(s, "sandbox_memory_mb", 512) or 512)
        )
        return cls(
            docker_binary=str(getattr(s, "sandbox_docker_binary", "docker") or "docker").strip(),
            image=str(getattr(s, "sandbox_image", "yu-manus-sandbox:latest") or "yu-manus-sandbox:latest").strip(),
            network_mode=str(getattr(s, "sandbox_network_mode", "none") or "none").strip(),
            cpus=max(0.1, cpus),
            memory_mb=max(64, mem),
            pids_limit=max(16, int(getattr(s, "sandbox_pids_limit", 128) or 128)),
            user=str(getattr(s, "sandbox_user", "65532:65532") or "65532:65532").strip(),
            read_only_rootfs=bool(getattr(s, "sandbox_read_only_rootfs", True)),
            tmpfs_mb=max(16, int(getattr(s, "sandbox_tmpfs_mb", 64) or 64)),
        )


def _validate_non_privileged_user(user: str) -> str:
    """强制校验容器运行用户必须为非特权账号（禁止 root 或 UID 0）。"""
    cleaned = (user or "").strip()
    if not cleaned:
        raise ValueError("sandbox container user must be non-empty non-root UID:GID")
    uid_part = cleaned.split(":", 1)[0].strip().lower()
    if uid_part in {"0", "root"}:
        raise ValueError(
            f"sandbox container refuses privileged user {user!r}; use non-root UID:GID"
        )
    return cleaned


def filter_container_env(env: Mapping[str, str] | None) -> dict[str, str]:
    """
    从白名单环境中再次剔除宿主 OS 路径变量与任何敏感凭据变量，仅保留安全变量注入容器。

    容器内基础 PATH / HOME 由预构建镜像自身提供。
    """
    if not env:
        return {}
    safe: dict[str, str] = {}
    for k, v in env.items():
        key = str(k).strip()
        if not key:
            continue
        upper = key.upper()
        if upper in _HOST_OS_ENV_SKIP:
            continue
        if _SENSITIVE_ENV_NAME_RE.search(key):
            continue
        safe[key] = str(v)
    return safe


def prepare_isolated_workspace_copy(
    workspace_root: Path,
    dest_root: Path,
    *,
    settings: Settings | None = None,
) -> Path:
    """
    将工作区复制到独立临时目录 ``dest_root``，跳过噪音目录与所有敏感禁读文件。

    复用 S1-T1 ``is_path_blocked_for_channel``，确保 ``.env`` / ``.env.*`` / ``.ssh`` /
    ``id_rsa`` / ``*.pem`` / ``*.key`` 假凭据样本绝不进入隔离副本。
    """
    s = settings or get_settings()
    src = workspace_root.resolve()
    dst = dest_root.resolve()
    dst.mkdir(parents=True, exist_ok=True)

    for cur_dir, dirnames, filenames in os.walk(src):
        cur_path = Path(cur_dir)
        # 剪枝噪音目录及敏感目录（如 .ssh / .aws / .gnupg / .kube）
        kept_dirs: list[str] = []
        for d in dirnames:
            if d in _COPY_IGNORE_DIRS:
                continue
            cand = cur_path / d
            if is_path_blocked_for_channel(cand, PrivacyChannel.INDEX, settings=s):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        rel_dir = cur_path.relative_to(src)
        target_dir = dst / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for fname in filenames:
            # S3-T1：禁止拷贝 worktree 的 .git 指针文件（防止泄露/共享宿主 Git 管理目录）
            if fname == ".git":
                continue
            src_file = cur_path / fname
            if is_path_blocked_for_channel(src_file, PrivacyChannel.INDEX, settings=s):
                continue
            try:
                shutil.copy2(src_file, target_dir / fname)
            except OSError:
                continue
    return dst


def build_docker_run_args(
    *,
    spec: ContainerSandboxSpec,
    copy_root: Path,
    rel_cwd: str,
    command: str,
    env: Mapping[str, str] | None = None,
    container_name: str,
) -> list[str]:
    """
    构造严格的 ``docker run`` 参数列表（纯函数，便于审计与确定性单测）。

    保证非特权、断网、只读根、最小挂载（仅独立临时副本）、资源上限与清洁环境。
    """
    user = _validate_non_privileged_user(spec.user)
    rel = (rel_cwd or ".").replace("\\", "/").strip().lstrip("/")
    if rel in {"", "."}:
        container_cwd = spec.container_workspace
    else:
        if ".." in Path(rel).parts:
            raise ValueError(f"container rel_cwd escapes workspace: {rel_cwd!r}")
        container_cwd = f"{spec.container_workspace}/{rel}"

    args: list[str] = [
        spec.docker_binary,
        "run",
        "--rm",
        "--name",
        container_name,
        "--network",
        spec.network_mode,
        "--user",
        user,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--cpus",
        f"{spec.cpus:g}",
        "--memory",
        f"{spec.memory_mb}m",
        "--memory-swap",
        f"{spec.memory_mb}m",
        "--pids-limit",
        str(spec.pids_limit),
    ]
    if spec.read_only_rootfs:
        args.append("--read-only")
    args.extend(
        [
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,size={spec.tmpfs_mb}m",
            "-v",
            f"{copy_root.resolve()}:{spec.container_workspace}:rw",
            "-w",
            container_cwd,
        ]
    )

    for k, v in sorted(filter_container_env(env).items()):
        args.extend(["-e", f"{k}={v}"])

    args.extend([spec.image, "sh", "-c", command])
    return args


class DockerSandboxRunner:
    """
    非特权临时容器隔离运行器（实现 ``IsolatedRunner`` 协议）。

    - 探活 ``is_available()`` 检查容器 CLI 与守护进程状态，不可用时返回明确原因；
    - 执行期始终操作独立临时工作副本，绝不挂载宿主敏感目录，超时主动 ``docker rm -f`` 清理。
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        spec: ContainerSandboxSpec | None = None,
    ) -> None:
        self._settings = settings
        self._spec_override = spec

    def _effective_spec(
        self,
        settings: Settings | None = None,
        limits: ExecutionLimits | None = None,
    ) -> ContainerSandboxSpec:
        """解析本次调用生效的容器安全规格。"""
        if self._spec_override is not None:
            return self._spec_override
        return ContainerSandboxSpec.from_settings(
            settings or self._settings, limits=limits
        )

    def is_available(self) -> tuple[bool, str]:
        """探测容器 CLI 与守护进程是否可用（仅探活，不执行业务命令）。"""
        spec = self._effective_spec()
        if not shutil.which(spec.docker_binary):
            return (
                False,
                f"container runtime CLI {spec.docker_binary!r} not found on PATH",
            )
        try:
            probe = subprocess.run(
                [spec.docker_binary, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"container daemon probe failed: {exc}"
        if probe.returncode != 0:
            detail = (probe.stderr or probe.stdout or "").strip()
            return (
                False,
                f"container daemon unavailable (exit={probe.returncode}): {detail}",
            )
        return True, f"docker_ready:{(probe.stdout or '').strip()}"

    def _force_remove_container(self, docker_binary: str, container_name: str) -> None:
        """超时或异常退出后尽力强制清理残留临时容器，吞掉清理异常避免掩盖主错误。"""
        try:
            subprocess.run(
                [docker_binary, "rm", "-f", container_name],
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except Exception:  # noqa: BLE001
            pass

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
        """在独立临时副本 + 非特权断网容器中执行命令并计算受影响文件。"""
        spec = self._effective_spec(settings=settings, limits=limits)
        run_tag = re.sub(r"[^a-zA-Z0-9_-]", "", (request.run_id or "run"))[:16] or "run"
        container_name = f"manus-sbx-{run_tag}-{uuid.uuid4().hex[:8]}"

        with tempfile.TemporaryDirectory(prefix="manus_sbx_") as tmp_dir:
            copy_root = prepare_isolated_workspace_copy(
                workspace_root,
                Path(tmp_dir) / "workspace",
                settings=settings,
            )
            before_snap = snapshot_workspace_files(copy_root)

            try:
                docker_cmd = build_docker_run_args(
                    spec=spec,
                    copy_root=copy_root,
                    rel_cwd=rel_cwd,
                    command=command,
                    env=env,
                    container_name=container_name,
                )
            except ValueError as exc:
                return RawProcessOutcome(
                    ok=False,
                    exit_code=-1,
                    exit_reason=ExitReason.LAUNCH_ERROR,
                    timed_out=False,
                    stdout="",
                    stderr="",
                    error=str(exc),
                    affected_files_override=[],
                )

            managed = run_managed_process(
                docker_cmd,
                shell=False,
                timeout_sec=limits.timeout_sec,
                max_output_chars=limits.max_output_chars,
                run_id=request.run_id,
                container_name=container_name,
                cleanup_fn=lambda: self._force_remove_container(
                    spec.docker_binary, container_name
                ),
            )
            if managed.exit_reason == ExitReason.LAUNCH_ERROR:
                return RawProcessOutcome(
                    ok=False,
                    exit_code=-1,
                    exit_reason=ExitReason.RUNTIME_UNAVAILABLE,
                    timed_out=False,
                    stdout="",
                    stderr="",
                    error=(
                        f"failed to launch container runtime: {managed.error}; "
                        "refusing to fall back to host"
                    ),
                    affected_files_override=[],
                    truncated=managed.truncated,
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
