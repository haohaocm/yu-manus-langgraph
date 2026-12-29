"""S1-T2（EXEC-API）：统一命令执行器双后端字段对拍、未授权零启动、环境白名单与 API 共口测试。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.execution import (
    ExecutionLimits,
    ExecutionRequest,
    ExitReason,
    IsolatedExecutor,
    LocalExecutor,
    TempCopyIsolatedRunner,
    build_sanitized_env,
    execute_command,
    get_executor,
)
from app.hitl.unified_policy import (
    ActionSource,
    ApprovalStore,
    describe_workspace_api_action,
    get_approval_store,
)
from app.main import app


def _pair_executors() -> tuple[LocalExecutor, IsolatedExecutor]:
    """构造一对可离线对拍的本地与隔离执行器。"""
    return LocalExecutor(), IsolatedExecutor(runner=TempCopyIsolatedRunner())


def _default_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """构造默认开启根内 shell 信任的测试配置。"""
    base: dict[str, Any] = {
        "workspace_root": str(tmp_path),
        "hitl_enabled": True,
        "hitl_trust_workspace_shell": True,
        "policy_network_shell_require_approval": True,
    }
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# 1. 双后端字段与语义对拍：成功 / 非零退出 / 无效目录 / 超时 / 空命令
# ---------------------------------------------------------------------------


def test_local_and_isolated_return_same_fields_across_scenarios(tmp_path: Path) -> None:
    """同一组成功、非零退出、无效目录、超时与空命令用例在两种后端返回完全相同字段与退出原因。"""
    local_ex, iso_ex = _pair_executors()

    # 为两种后端准备独立干净工作区
    ws_local = tmp_path / "ws_local"
    ws_iso = tmp_path / "ws_iso"
    ws_local.mkdir()
    ws_iso.mkdir()
    s_local = _default_settings(ws_local)
    s_iso = _default_settings(ws_iso)

    # (a) 成功退出 + 文件写入（检验 affected_files 与隔离不污染原工作区）
    cmd_ok = (
        'python -c "from pathlib import Path; '
        "Path('hello_exec.txt').write_text('ok', encoding='utf-8'); "
        "print('exec-ok-42')\""
    )
    r_loc = local_ex.execute(
        ExecutionRequest(command=cmd_ok, workspace_root=ws_local),
        settings=s_local,
    )
    r_iso = iso_ex.execute(
        ExecutionRequest(command=cmd_ok, workspace_root=ws_iso),
        settings=s_iso,
    )
    assert set(r_loc.to_dict().keys()) == set(r_iso.to_dict().keys())
    assert r_loc.ok is True and r_iso.ok is True
    assert r_loc.backend == "local" and r_iso.backend == "isolated"
    assert r_loc.exit_code == 0 and r_iso.exit_code == 0
    assert r_loc.exit_reason == ExitReason.COMPLETED
    assert r_iso.exit_reason == ExitReason.COMPLETED
    assert r_loc.timed_out is False and r_iso.timed_out is False
    assert "exec-ok-42" in r_loc.stdout and "exec-ok-42" in r_iso.stdout
    assert "hello_exec.txt" in r_loc.affected_files
    assert "hello_exec.txt" in r_iso.affected_files
    # 隔离执行器操作临时副本，不污染原工作区
    assert (ws_local / "hello_exec.txt").exists()
    assert not (ws_iso / "hello_exec.txt").exists()
    assert [e.kind for e in r_loc.events] == ["started", "stdout", "finished"]
    assert [e.kind for e in r_iso.events] == ["started", "stdout", "finished"]

    # (b) 非零退出 + stderr
    cmd_fail = 'python -c "import sys; sys.stderr.write(\'bad-err\\n\'); raise SystemExit(7)"'
    r_loc_nz = local_ex.execute(
        ExecutionRequest(command=cmd_fail, workspace_root=ws_local),
        settings=s_local,
    )
    r_iso_nz = iso_ex.execute(
        ExecutionRequest(command=cmd_fail, workspace_root=ws_iso),
        settings=s_iso,
    )
    assert set(r_loc_nz.to_dict().keys()) == set(r_iso_nz.to_dict().keys())
    assert r_loc_nz.ok is True and r_iso_nz.ok is True
    assert r_loc_nz.exit_code == 7 and r_iso_nz.exit_code == 7
    assert r_loc_nz.exit_reason == ExitReason.NONZERO_EXIT
    assert r_iso_nz.exit_reason == ExitReason.NONZERO_EXIT
    assert "bad-err" in r_loc_nz.stderr and "bad-err" in r_iso_nz.stderr

    # (c) 无效目录（不存在）
    r_loc_cwd = local_ex.execute(
        ExecutionRequest(
            command='python -c "print(1)"',
            working_directory="missing_sub_dir",
            workspace_root=ws_local,
        ),
        settings=s_local,
    )
    r_iso_cwd = iso_ex.execute(
        ExecutionRequest(
            command='python -c "print(1)"',
            working_directory="missing_sub_dir",
            workspace_root=ws_iso,
        ),
        settings=s_iso,
    )
    assert set(r_loc_cwd.to_dict().keys()) == set(r_iso_cwd.to_dict().keys())
    assert r_loc_cwd.ok is False and r_iso_cwd.ok is False
    assert r_loc_cwd.exit_reason == ExitReason.INVALID_CWD
    assert r_iso_cwd.exit_reason == ExitReason.INVALID_CWD
    assert r_loc_cwd.affected_files == [] and r_iso_cwd.affected_files == []

    # (d) 超时
    cmd_timeout = 'python -c "import time; time.sleep(5)"'
    short_limits = ExecutionLimits(timeout_sec=0.4, max_output_chars=4096)
    r_loc_to = local_ex.execute(
        ExecutionRequest(command=cmd_timeout, workspace_root=ws_local, limits=short_limits),
        settings=s_local,
    )
    r_iso_to = iso_ex.execute(
        ExecutionRequest(command=cmd_timeout, workspace_root=ws_iso, limits=short_limits),
        settings=s_iso,
    )
    assert set(r_loc_to.to_dict().keys()) == set(r_iso_to.to_dict().keys())
    assert r_loc_to.ok is True and r_iso_to.ok is True
    assert r_loc_to.timed_out is True and r_iso_to.timed_out is True
    assert r_loc_to.exit_code == -1 and r_iso_to.exit_code == -1
    assert r_loc_to.exit_reason == ExitReason.TIMEOUT
    assert r_iso_to.exit_reason == ExitReason.TIMEOUT
    assert "timed out" in r_loc_to.stderr.lower()
    assert "timed out" in r_iso_to.stderr.lower()

    # (e) 空命令
    r_loc_empty = local_ex.execute(
        ExecutionRequest(command="   ", workspace_root=ws_local),
        settings=s_local,
    )
    r_iso_empty = iso_ex.execute(
        ExecutionRequest(command="   ", workspace_root=ws_iso),
        settings=s_iso,
    )
    assert set(r_loc_empty.to_dict().keys()) == set(r_iso_empty.to_dict().keys())
    assert r_loc_empty.exit_reason == ExitReason.INVALID_COMMAND
    assert r_iso_empty.exit_reason == ExitReason.INVALID_COMMAND


# ---------------------------------------------------------------------------
# 2. 未授权请求严禁启动进程（process_starts == 0）
# ---------------------------------------------------------------------------


def test_unauthorized_requests_never_spawn_process(tmp_path: Path, monkeypatch) -> None:
    """黑名单、关闭信任未审批、网络命令与目录出逃在两种后端下进程启动次数均为 0。"""
    spawns = 0
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def _counting_run(*args: Any, **kwargs: Any):
        nonlocal spawns
        spawns += 1
        return real_run(*args, **kwargs)

    def _counting_popen(*args: Any, **kwargs: Any):
        nonlocal spawns
        spawns += 1
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)
    monkeypatch.setattr(subprocess, "Popen", _counting_popen)

    local_ex, iso_ex = _pair_executors()
    s_strict = _default_settings(tmp_path, hitl_trust_workspace_shell=False)
    s_trusted = _default_settings(tmp_path, hitl_trust_workspace_shell=True)

    cases = [
        (ExecutionRequest(command="rm -rf /tmp/demo", workspace_root=tmp_path), s_trusted),
        (ExecutionRequest(command="curl https://example.com", workspace_root=tmp_path), s_trusted),
        (ExecutionRequest(command='python -c "print(1)"', working_directory="../", workspace_root=tmp_path), s_trusted),
        (ExecutionRequest(command='python -c "print(1)"', workspace_root=tmp_path), s_strict),
    ]
    for ex in (local_ex, iso_ex):
        for req, s in cases:
            res = ex.execute(req, settings=s)
            assert res.ok is False
            assert res.exit_reason == ExitReason.UNAUTHORIZED
            assert any(e.kind == "denied" for e in res.events)

    assert spawns == 0


# ---------------------------------------------------------------------------
# 3. 环境变量白名单：默认剥离宿主密钥，仅透传白名单项
# ---------------------------------------------------------------------------


def test_env_allowlist_strips_host_secrets_in_child_process(
    tmp_path: Path, monkeypatch
) -> None:
    """宿主密钥变量不进入子进程；显式加入白名单的变量才可见。"""
    fake_secret = "sk-proj-EnvSecretMustNeverLeak1234567890"
    monkeypatch.setenv("OPENAI_API_KEY", fake_secret)
    monkeypatch.setenv("MY_ALLOWED_FLAG", "visible-value")

    sanitized_default = build_sanitized_env()
    assert "OPENAI_API_KEY" not in sanitized_default
    assert "MY_ALLOWED_FLAG" not in sanitized_default

    cmd = (
        'python -c "import os; '
        "print('KEY=' + str(os.environ.get('OPENAI_API_KEY'))); "
        "print('FLAG=' + str(os.environ.get('MY_ALLOWED_FLAG')))\""
    )
    s = _default_settings(tmp_path)
    res_default = execute_command(
        ExecutionRequest(command=cmd, workspace_root=tmp_path),
        backend="local",
        settings=s,
    )
    assert res_default.ok is True and res_default.exit_code == 0
    assert fake_secret not in res_default.stdout
    assert "KEY=None" in res_default.stdout
    assert "FLAG=None" in res_default.stdout

    # 显式把 MY_ALLOWED_FLAG 加入配置白名单，子进程可读到它但依然读不到 OPENAI_API_KEY
    s_allow = _default_settings(tmp_path, execution_env_allowlist="MY_ALLOWED_FLAG")
    res_allow = execute_command(
        ExecutionRequest(command=cmd, workspace_root=tmp_path),
        backend="local",
        settings=s_allow,
    )
    assert res_allow.ok is True and res_allow.exit_code == 0
    assert "KEY=None" in res_allow.stdout
    assert "FLAG=visible-value" in res_allow.stdout


# ---------------------------------------------------------------------------
# 4. 隔离运行时不可用：明确报错停止，绝不静默回退宿主机
# ---------------------------------------------------------------------------


def test_isolated_unavailable_never_falls_back_to_host(tmp_path: Path, monkeypatch) -> None:
    """容器命令不存在时，选择 isolated 明确返回 RUNTIME_UNAVAILABLE，宿主业务进程启动为 0。

    不依赖本机是否安装 Docker：CI runner 上 ``docker`` 存在，探活 ``docker info`` 会启动进程，
    不能把「找不到 docker」当作不可用前提。
    """
    spawns = 0
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def _counting_run(*args: Any, **kwargs: Any):
        nonlocal spawns
        spawns += 1
        return real_run(*args, **kwargs)

    def _counting_popen(*args: Any, **kwargs: Any):
        nonlocal spawns
        spawns += 1
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)
    monkeypatch.setattr(subprocess, "Popen", _counting_popen)

    missing_runtime = "yu-manus-missing-container-runtime"
    s = _default_settings(
        tmp_path,
        execution_backend="isolated",
        sandbox_docker_binary=missing_runtime,
    )
    res = execute_command(
        ExecutionRequest(command='python -c "print(1)"', workspace_root=tmp_path),
        settings=s,
    )
    assert res.ok is False
    assert res.backend == "isolated"
    assert res.exit_reason == ExitReason.RUNTIME_UNAVAILABLE
    assert "refusing to fall back" in (res.error or "").lower()
    assert spawns == 0

    # 工作区 API 在 isolated 不可用时返回 503 且不启动宿主进程
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("EXECUTION_BACKEND", "isolated")
    monkeypatch.setenv("SANDBOX_DOCKER_BINARY", missing_runtime)
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("HITL_TRUST_WORKSPACE_SHELL", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        resp = client.post(
            "/workspace/shell",
            json={"command": 'python -c "print(1)"', "working_directory": "."},
        )
        assert resp.status_code == 503
        assert spawns == 0
    finally:
        monkeypatch.delenv("EXECUTION_BACKEND", raising=False)
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 5. 前端工作区 POST /workspace/shell 与执行器同一入口 + 绑定审批放行
# ---------------------------------------------------------------------------


def test_workspace_shell_api_uses_unified_executor_and_reports_fields(
    tmp_path: Path, monkeypatch
) -> None:
    """POST /workspace/shell 透出 backend / exit_reason / affected_files / events 并支持绑定凭证。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("EXECUTION_BACKEND", "local")
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("HITL_TRUST_WORKSPACE_SHELL", "false")
    get_settings.cache_clear()
    get_approval_store().clear()

    try:
        client = TestClient(app)
        cmd = (
            'python -c "from pathlib import Path; '
            "Path('created_via_api.txt').write_text('hi', encoding='utf-8'); "
            "print('api-exec-ok')\""
        )
        # 无凭证 → 403 且文件未生成
        r_denied = client.post(
            "/workspace/shell",
            json={"command": cmd, "working_directory": "."},
        )
        assert r_denied.status_code == 403
        assert not (tmp_path / "created_via_api.txt").exists()

        # 签发绑定审批凭证 → 200 且返回统一执行器字段
        desc = describe_workspace_api_action(
            "shell",
            command=cmd,
            working_directory=".",
            workspace_root=tmp_path,
            task_id="ws-task-1",
        )
        grant = get_approval_store().issue(desc, ttl_sec=120.0, max_uses=1)
        r_ok = client.post(
            "/workspace/shell",
            json={
                "command": cmd,
                "working_directory": ".",
                "grant_id": grant.grant_id,
                "task_id": "ws-task-1",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        data = r_ok.json()
        assert data["ok"] is True
        assert data["backend"] == "local"
        assert data["exit_code"] == 0
        assert data["exit_reason"] == "completed"
        assert "api-exec-ok" in data["stdout"]
        assert "created_via_api.txt" in data["affected_files"]
        assert any(ev["kind"] == "finished" for ev in data["events"])
        assert data["policy_source"] == f"approval_grant:{grant.grant_id}"
    finally:
        get_settings.cache_clear()
        get_approval_store().clear()


def test_get_executor_rejects_unknown_backend() -> None:
    """未知后端名显式报错，避免静默切换。"""
    assert isinstance(get_executor("local"), LocalExecutor)
    assert isinstance(get_executor("isolated"), IsolatedExecutor)
    try:
        get_executor("mystery_backend")
    except ValueError as exc:
        assert "unknown execution backend" in str(exc).lower()
    else:
        raise AssertionError("expected ValueError for unknown backend")
