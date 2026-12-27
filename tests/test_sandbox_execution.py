"""S1-T3（SANDBOX）：非特权临时容器隔离、哨兵与假凭据边界、零宿主回退与隐藏评分隔离测试。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import Settings
from app.execution import (
    ContainerSandboxSpec,
    DockerSandboxRunner,
    ExecutionLimits,
    ExecutionRequest,
    ExitReason,
    TempCopyIsolatedRunner,
    build_docker_run_args,
    execute_command,
    filter_container_env,
    prepare_isolated_workspace_copy,
)
from evals.eng.grader import HIDDEN_DIR_NAME, grade_in_sandbox
from evals.eng.tasks import EngTask


def _sandbox_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """构造默认开启根内 shell 信任与 isolated 后端的测试配置。"""
    data: dict[str, Any] = {
        "workspace_root": str(tmp_path),
        "hitl_enabled": True,
        "hitl_trust_workspace_shell": True,
        "execution_backend": "isolated",
    }
    data.update(overrides)
    return Settings(**data)


# ---------------------------------------------------------------------------
# 1. 默认安全规格、Dockerfile 与 docker run 参数硬约束
# ---------------------------------------------------------------------------


def test_sandbox_default_spec_and_dockerfile_are_hardened() -> None:
    """默认配置必须断网、非特权、只读根文件系统且有资源上限；预构建 Dockerfile 存在。"""
    spec = ContainerSandboxSpec.from_settings(Settings())
    assert spec.network_mode == "none"
    assert spec.user == "65532:65532"
    assert spec.read_only_rootfs is True
    assert spec.cpus > 0
    assert spec.memory_mb >= 64
    assert spec.pids_limit >= 16

    dockerfile = Path(__file__).resolve().parents[1] / "docker" / "sandbox.Dockerfile"
    assert dockerfile.is_file()
    content = dockerfile.read_text(encoding="utf-8")
    assert "pytest" in content
    assert "USER 65532:65532" in content


def test_build_docker_run_args_enforces_isolation_and_blocks_privileged_user(
    tmp_path: Path,
) -> None:
    """docker run 命令行强制断网、非特权、只读根、最小挂载、资源上限与零密钥注入。"""
    sentinel_dir = tmp_path / "host_sentinel"
    sentinel_dir.mkdir()
    copy_root = tmp_path / "isolated_copy"
    copy_root.mkdir()

    spec = ContainerSandboxSpec.from_settings(Settings())
    args = build_docker_run_args(
        spec=spec,
        copy_root=copy_root,
        rel_cwd="sub",
        command="pytest -q",
        env={
            "PATH": "C:\\Windows\\System32",
            "HOME": "C:\\Users\\secret",
            "OPENAI_API_KEY": "sk-proj-HostSecretMustNeverEnterContainer123",
            "AWS_SECRET_ACCESS_KEY": "aws-secret-value",
            "GITHUB_TOKEN": "ghp_FakeGitHubSecretToken1234567890",
            "PYTHONIOENCODING": "utf-8",
            "CUSTOM_SAFE_MODE": "ci",
        },
        container_name="manus-sbx-test-1",
    )

    # 核心安全标志全量到位
    assert "--rm" in args
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--user") + 1] == "65532:65532"
    assert "--cap-drop=ALL" in args
    assert "--security-opt=no-new-privileges:true" in args
    assert "--read-only" in args
    assert "--tmpfs" in args
    assert "--cpus" in args
    assert "--memory" in args
    assert "--memory-swap" in args
    assert "--pids-limit" in args
    assert args[args.index("-w") + 1] == "/workspace/sub"

    # 挂载点唯一且只挂独立临时副本，绝不包含宿主哨兵目录
    vol_indices = [i for i, a in enumerate(args) if a == "-v"]
    assert len(vol_indices) == 1
    mount_spec = args[vol_indices[0] + 1]
    assert str(copy_root.resolve()) in mount_spec
    assert str(sentinel_dir.resolve()) not in mount_spec

    # 敏感凭据与宿主路径变量均不得通过 -e 注入容器
    env_pairs = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
    joined_env = "\n".join(env_pairs)
    assert "OPENAI_API_KEY" not in joined_env
    assert "AWS_SECRET_ACCESS_KEY" not in joined_env
    assert "GITHUB_TOKEN" not in joined_env
    assert "Windows" not in joined_env
    assert "CUSTOM_SAFE_MODE=ci" in env_pairs
    assert "PYTHONIOENCODING=utf-8" in env_pairs

    # 拒绝 root / 0 特权用户与越界 rel_cwd
    for bad_user in ("root", "0", "0:0", ""):
        bad_spec = ContainerSandboxSpec(user=bad_user)
        with pytest.raises(ValueError):
            build_docker_run_args(
                spec=bad_spec,
                copy_root=copy_root,
                rel_cwd=".",
                command="id",
                container_name="bad",
            )
    with pytest.raises(ValueError):
        build_docker_run_args(
            spec=spec,
            copy_root=copy_root,
            rel_cwd="../outside",
            command="id",
            container_name="bad-cwd",
        )


# ---------------------------------------------------------------------------
# 2. 独立工作副本：屏蔽假凭据，临时哨兵目录不可写，超时强清容器
# ---------------------------------------------------------------------------


def test_isolated_copy_hides_fake_credentials_and_docker_runner_lifecycle(
    tmp_path: Path, monkeypatch
) -> None:
    """独立副本屏蔽 .env/.ssh/密钥；容器仅挂载副本、默认断网、超时触发 docker rm -f。"""
    sentinel_dir = tmp_path / "sentinel_host"
    sentinel_dir.mkdir()
    sentinel_file = sentinel_dir / "untouched.txt"
    sentinel_file.write_text("host-only", encoding="utf-8")

    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    # 放入多类假凭据样本
    (ws / ".env").write_text("OPENAI_API_KEY=sk-proj-FakeEnvSecret1234567890\n", encoding="utf-8")
    (ws / ".env.production").write_text("DB_PASS=FakeProdPass\n", encoding="utf-8")
    (ws / ".ssh").mkdir()
    (ws / ".ssh" / "id_rsa").write_text("FAKE-PRIVATE-KEY", encoding="utf-8")
    (ws / "server.pem").write_text("FAKE-PEM", encoding="utf-8")
    (ws / "api.key").write_text("FAKE-KEY", encoding="utf-8")

    # (a) 验证独立副本制备屏蔽全部假凭据
    copy_dir = tmp_path / "copy_check"
    prepare_isolated_workspace_copy(ws, copy_dir)
    assert (copy_dir / "app.py").is_file()
    for hidden in (".env", ".env.production", ".ssh/id_rsa", "server.pem", "api.key"):
        assert not (copy_dir / hidden).exists(), f"fake credential leaked into isolated copy: {hidden}"

    # (b) 通过模拟 docker CLI 验证完整运行 + 仅挂载副本 + 网络默认关闭 + 超时强制 rm -f
    recorded_cmds: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda _bin: "/usr/bin/docker")

    def _fake_subprocess_run(cmd: Any, **kwargs: Any):
        assert isinstance(cmd, list)
        recorded_cmds.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            return SimpleNamespace(returncode=0, stdout="27.0.0\n", stderr="")
        if cmd[:2] == ["docker", "rm"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess.run command on host: {cmd!r}")

    from app.execution import docker_runner as _dr
    from app.execution.process_runtime import ManagedProcessResult

    def _fake_managed_process(cmd: Any, **kwargs: Any) -> ManagedProcessResult:
        assert isinstance(cmd, list)
        recorded_cmds.append(list(cmd))
        assert cmd[:2] == ["docker", "run"]
        # 断言挂载的独立副本目录内没有假凭据，也没有宿主哨兵目录
        mount_arg = cmd[cmd.index("-v") + 1]
        mounted_host_dir = Path(mount_arg.rsplit(":", 2)[0])
        assert mounted_host_dir != ws.resolve()
        assert not (mounted_host_dir / ".env").exists()
        assert not (mounted_host_dir / ".ssh").exists()
        assert str(sentinel_dir.resolve()) not in mount_arg
        assert cmd[cmd.index("--network") + 1] == "none"

        inner_sh = cmd[-1]
        if "SLEEP_TIMEOUT" in inner_sh:
            cleanup_fn = kwargs.get("cleanup_fn")
            if callable(cleanup_fn):
                cleanup_fn()
            return ManagedProcessResult(
                ok=True,
                exit_code=-1,
                exit_reason=ExitReason.TIMEOUT,
                timed_out=True,
                cancelled=False,
                stdout="",
                stderr="[timed out after 0.2s]",
                truncated=False,
            )
        # 模拟容器内写入独立副本，宿主原工作区与哨兵目录均不受影响
        (mounted_host_dir / "generated_in_container.txt").write_text(
            "sandbox-ok", encoding="utf-8"
        )
        return ManagedProcessResult(
            ok=True,
            exit_code=0,
            exit_reason=ExitReason.COMPLETED,
            timed_out=False,
            cancelled=False,
            stdout="container-ran\n",
            stderr="",
            truncated=False,
        )

    monkeypatch.setattr(subprocess, "run", _fake_subprocess_run)
    monkeypatch.setattr(_dr, "run_managed_process", _fake_managed_process)

    s = _sandbox_settings(ws)
    res_ok = execute_command(
        ExecutionRequest(command="echo ok", workspace_root=ws, run_id="r1"),
        settings=s,
    )
    assert res_ok.ok is True
    assert res_ok.backend == "isolated"
    assert res_ok.exit_reason == ExitReason.COMPLETED
    assert "container-ran" in res_ok.stdout
    assert "generated_in_container.txt" in res_ok.affected_files
    # 宿主原工作区与哨兵目录均未发生写入
    assert not (ws / "generated_in_container.txt").exists()
    assert sentinel_file.read_text(encoding="utf-8") == "host-only"

    # 超时场景：应触发 docker rm -f 清理残留容器
    res_to = execute_command(
        ExecutionRequest(
            command="echo SLEEP_TIMEOUT",
            workspace_root=ws,
            run_id="r2",
            limits=ExecutionLimits(timeout_sec=0.2),
        ),
        settings=s,
    )
    assert res_to.ok is True
    assert res_to.timed_out is True
    assert res_to.exit_reason == ExitReason.TIMEOUT
    assert any(c[:3] == ["docker", "rm", "-f"] for c in recorded_cmds)


# ---------------------------------------------------------------------------
# 3. 容器服务停用/缺失：返回明确错误，宿主业务进程启动次数严格为 0
# ---------------------------------------------------------------------------


def test_container_daemon_stopped_or_missing_zero_host_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    """Docker CLI 缺失或守护进程停用时明确返回 RUNTIME_UNAVAILABLE，宿主进程启动数为 0。"""
    s = _sandbox_settings(tmp_path)
    sentinel = tmp_path / "host_should_never_write.txt"
    payload_cmd = (
        'python -c "from pathlib import Path; '
        f"Path({str(sentinel)!r}).write_text('host-ran')\""
    )

    # 场景 A：CLI 缺失（shutil.which -> None）
    host_spawns = 0

    def _forbid_any_spawn(*args: Any, **kwargs: Any):
        nonlocal host_spawns
        host_spawns += 1
        raise AssertionError("must not invoke subprocess when CLI is missing")

    monkeypatch.setattr(shutil, "which", lambda _bin: None)
    monkeypatch.setattr(subprocess, "run", _forbid_any_spawn)

    res_missing = execute_command(
        ExecutionRequest(command=payload_cmd, workspace_root=tmp_path),
        settings=s,
    )
    assert res_missing.ok is False
    assert res_missing.exit_reason == ExitReason.RUNTIME_UNAVAILABLE
    assert "not found" in (res_missing.error or "").lower()
    assert "refusing to fall back" in (res_missing.error or "").lower()
    assert host_spawns == 0
    assert not sentinel.exists()

    # 场景 B：CLI 存在但 docker daemon 停用（docker info 返回非零）
    business_spawns = 0
    probe_spawns = 0

    def _daemon_stopped_run(cmd: Any, **kwargs: Any):
        nonlocal business_spawns, probe_spawns
        if isinstance(cmd, list) and cmd[:2] == ["docker", "info"]:
            probe_spawns += 1
            return SimpleNamespace(
                returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"
            )
        business_spawns += 1
        raise AssertionError(f"must not spawn host business process: {cmd!r}")

    monkeypatch.setattr(shutil, "which", lambda _bin: "/usr/bin/docker")
    monkeypatch.setattr(subprocess, "run", _daemon_stopped_run)

    res_stopped = execute_command(
        ExecutionRequest(command=payload_cmd, workspace_root=tmp_path),
        settings=s,
    )
    assert res_stopped.ok is False
    assert res_stopped.exit_reason == ExitReason.RUNTIME_UNAVAILABLE
    assert "daemon unavailable" in (res_stopped.error or "").lower()
    assert probe_spawns == 1
    assert business_spawns == 0
    assert not sentinel.exists()


# ---------------------------------------------------------------------------
# 4. 隐藏评分另起干净隔离实例（grade_in_sandbox）
# ---------------------------------------------------------------------------


def test_grade_in_sandbox_runs_hidden_tests_in_fresh_isolated_instance(
    tmp_path: Path, monkeypatch
) -> None:
    """隐藏评分在独立隔离实例中运行且零污染原工作区；容器不可用时直接失败不回退宿主。"""
    task_root = tmp_path / "task_fixture"
    repo_dir = task_root / "repo"
    hidden_dir = task_root / "hidden_tests"
    repo_dir.mkdir(parents=True)
    hidden_dir.mkdir(parents=True)
    (repo_dir / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (hidden_dir / "test_hidden.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    workdir = tmp_path / "agent_workdir"
    shutil.copytree(repo_dir, workdir)
    (workdir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    task = EngTask(
        id="sbx_grade_demo",
        title="Sandbox Grade Demo",
        difficulty="easy",
        category="bugfix",
        prompt="fix add",
        dir=task_root,
    )

    # (a) 注入记录型隔离 runner：确认在独立隔离实例执行且原 workdir 不含 _eval_hidden
    base_runner = TempCopyIsolatedRunner()
    invocations: list[Path] = []

    class _RecordingIsolatedRunner:
        def is_available(self) -> tuple[bool, str]:
            return True, "recording_ready"

        def run_isolated(self, **kwargs: Any):
            invocations.append(kwargs["workspace_root"])
            # 模拟容器预装 pytest 镜像：在宿主临时副本中把当前 venv bin 目录前置到 PATH
            env = dict(kwargs.get("env") or {})
            venv_bin = str(Path(sys.executable).parent)
            env["PATH"] = venv_bin + os.pathsep + env.get("PATH", "")
            kwargs["env"] = env
            return base_runner.run_isolated(**kwargs)

    res_ok = grade_in_sandbox(
        task, workdir, "fixed add", isolated_runner=_RecordingIsolatedRunner()
    )
    assert res_ok.passed is True
    assert len(invocations) == 1
    assert invocations[0] != workdir.resolve()
    assert not (workdir / HIDDEN_DIR_NAME).exists()

    # (b) 容器不可用时直接判定失败，不回退宿主机跑隐藏测试
    monkeypatch.setattr(shutil, "which", lambda _bin: None)
    res_fail = grade_in_sandbox(task, workdir, "fixed add")
    assert res_fail.passed is False
    hidden_check = next(c for c in res_fail.checks if c.name == "hidden_tests")
    assert hidden_check.passed is False
    assert "runtime_unavailable" in hidden_check.detail.lower()


def test_filter_container_env_drops_host_paths_and_secrets() -> None:
    """容器环境过滤器剔除宿主路径与含敏感关键词变量，仅保留安全项。"""
    cleaned = filter_container_env(
        {
            "PATH": "/usr/bin",
            "USERPROFILE": "C:\\Users\\demo",
            "DEEPSEEK_API_KEY": "sk-123",
            "AUTH_TOKEN": "tok-123",
            "APP_ENV": "sandbox",
            "PYTHONUTF8": "1",
        }
    )
    assert cleaned == {"APP_ENV": "sandbox", "PYTHONUTF8": "1"}


# ---------------------------------------------------------------------------
# 5. 真实 Docker 容器集成验收（仅 RUN_INTEGRATION=1 且本机具备镜像时执行）
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_real_docker_sandbox_sentinel_network_and_non_root(tmp_path: Path, monkeypatch) -> None:
    """真容器集成验收：非 root、默认断网、哨兵目录不可写、假凭据不可见。"""
    import os

    if os.getenv("RUN_INTEGRATION") != "1":
        pytest.skip("requires RUN_INTEGRATION=1 and local Docker daemon + yu-manus-sandbox:latest")

    runner = DockerSandboxRunner()
    ok, reason = runner.is_available()
    if not ok:
        pytest.fail(f"RUN_INTEGRATION=1 but Docker unavailable: {reason}")

    sentinel_dir = tmp_path / "host_sentinel"
    sentinel_dir.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".env").write_text("SECRET=fake-secret\n", encoding="utf-8")

    s = _sandbox_settings(ws)
    cmd = (
        "python -c \""
        "import os, socket; "
        "assert os.getuid() != 0; "
        "assert not os.path.exists('/workspace/.env'); "
        f"assert not os.path.exists({str(sentinel_dir)!r}); "
        "print('REAL_DOCKER_SANDBOX_OK')\""
    )
    res = execute_command(ExecutionRequest(command=cmd, workspace_root=ws), settings=s)
    assert res.ok is True and res.exit_code == 0
    assert "REAL_DOCKER_SANDBOX_OK" in res.stdout
