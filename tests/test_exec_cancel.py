"""
S1-T4（EXEC-CANCEL）可靠停止专项测试。

覆盖：
1. ``BoundedStreamBuffer`` 分段限量：高速灌入海量输出仍受上限约束，保留尾部与明确截断标记；
2. ``stdout`` 与 ``stderr`` 双线程并行消费不死锁，均遵守输出上限且保留各自尾部；
3. 启动持续输出并派生子进程的真实程序，按 ``run_id`` 取消后 5 秒内整棵进程树无残留；
4. 重复取消幂等安全，且同时运行的另一 ``run_id`` 正常完成不受影响；
5. ``app.runtime.cancel_registry.request_cancel`` 端到端联动强杀进程树，预取消 0 进程启动；
6. ``DockerSandboxRunner`` 取消时触发 ``docker rm -f <container_name>`` 清理且无残留句柄。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.execution import (
    BoundedStreamBuffer,
    DockerSandboxRunner,
    ExecutionLimits,
    ExecutionRequest,
    ExecutionResult,
    ExitReason,
    IsolatedExecutor,
    LocalExecutor,
    cancel_execution_run,
    clear_execution_cancel,
    get_process_registry,
    reset_execution_registry_for_tests,
)
from app.runtime.cancel_registry import (
    begin_run,
    request_cancel,
    reset_cancel_registry_for_tests,
)


def _is_pid_alive(pid: int) -> bool:
    """跨平台探测指定 PID 是否仍在运行。"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.05) -> bool:
    """在超时窗口内轮询谓词直至为真。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _local_settings(workspace: Path, *, path_lock: bool = False) -> Settings:
    """构造测试用本地执行配置。"""
    return Settings(
        workspace_root=str(workspace),
        execution_backend="local",
        tool_path_lock=path_lock,
    )


@pytest.fixture(autouse=True)
def _clean_registries():
    """确保每个用例前后取消与进程注册表完全干净。"""
    reset_cancel_registry_for_tests()
    reset_execution_registry_for_tests()
    yield
    reset_cancel_registry_for_tests()
    reset_execution_registry_for_tests()


# ---------------------------------------------------------------------------
# 1. BoundedStreamBuffer 分段限量与尾部保留
# ---------------------------------------------------------------------------


def test_bounded_stream_buffer_caps_memory_keeps_tail_and_marker() -> None:
    """海量写入时总输出严格受限，且包含截断标记与最后写入的尾部内容。"""
    buf = BoundedStreamBuffer(max_chars=512)
    buf.append("HEADER_START\n")
    for i in range(4000):
        buf.append(f"line-{i:05d}-" + ("x" * 60) + "\n")
    buf.append("FINAL_TAIL_SENTINEL_9999\n")

    rendered, truncated = buf.render()
    assert truncated is True
    assert len(rendered) <= 512
    assert "truncated" in rendered
    assert "kept tail" in rendered
    assert "FINAL_TAIL_SENTINEL_9999" in rendered
    assert buf.dropped_chars > 200_000


# ---------------------------------------------------------------------------
# 2. stdout 与 stderr 并行消费不死锁 + 各自保留尾部
# ---------------------------------------------------------------------------


def test_parallel_stdout_stderr_consumption_no_deadlock_and_tail_preserved(
    tmp_path: Path,
) -> None:
    """同时高速刷屏 stdout 与 stderr 时不死锁、遵守上限且保留各自尾部与截断标记。"""
    script = tmp_path / "flood.py"
    script.write_text(
        "import sys\n"
        "for i in range(2500):\n"
        "    sys.stdout.write(f'OUT-{i:05d}-' + ('A' * 80) + '\\n')\n"
        "    sys.stderr.write(f'ERR-{i:05d}-' + ('B' * 80) + '\\n')\n"
        "sys.stdout.write('OUT_TAIL_END_MARKER\\n')\n"
        "sys.stderr.write('ERR_TAIL_END_MARKER\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.flush()\n",
        encoding="utf-8",
    )
    exe = LocalExecutor()
    res = exe.execute(
        ExecutionRequest(
            command=f'"{sys.executable}" "{script}"',
            workspace_root=tmp_path,
            limits=ExecutionLimits(timeout_sec=15.0, max_output_chars=1024),
            run_id="run-flood-1",
            skip_policy_check=True,
        ),
        settings=_local_settings(tmp_path),
    )

    assert res.ok is True
    assert res.exit_code == 0
    assert res.exit_reason == ExitReason.COMPLETED
    assert res.truncated is True
    assert len(res.stdout) <= 1024
    assert len(res.stderr) <= 1024
    assert "truncated" in res.stdout
    assert "truncated" in res.stderr
    assert "OUT_TAIL_END_MARKER" in res.stdout
    assert "ERR_TAIL_END_MARKER" in res.stderr
    assert get_process_registry().active_count("run-flood-1") == 0


# ---------------------------------------------------------------------------
# 3. 持续输出 + 派生子进程：按 run_id 取消后 5 秒内整棵进程树无残留，重复取消安全
# ---------------------------------------------------------------------------


def _write_spawner_script(tmp_path: Path, pid_file: Path) -> Path:
    """生成测试脚本：先派生持续输出的子进程并落盘父/子 PID，再持续高频刷屏。"""
    child = tmp_path / "child_worker.py"
    child.write_text(
        "import sys, time\n"
        "i = 0\n"
        "while True:\n"
        "    i += 1\n"
        "    sys.stdout.write(f'child-out-{i}\\n')\n"
        "    sys.stderr.write(f'child-err-{i}\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.flush()\n"
        "    time.sleep(0.02)\n",
        encoding="utf-8",
    )
    parent = tmp_path / "parent_spawner.py"
    parent.write_text(
        "import os, subprocess, sys, time\n"
        f"child_script = {str(child)!r}\n"
        f"pid_file = {str(pid_file)!r}\n"
        "child_proc = subprocess.Popen([sys.executable, child_script])\n"
        "with open(pid_file, 'w', encoding='utf-8') as f:\n"
        "    f.write(f'{os.getpid()},{child_proc.pid}')\n"
        "    f.flush()\n"
        "i = 0\n"
        "while True:\n"
        "    i += 1\n"
        "    sys.stdout.write(f'parent-out-{i}-' + ('P' * 120) + '\\n')\n"
        "    sys.stderr.write(f'parent-err-{i}-' + ('E' * 120) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.flush()\n"
        "    time.sleep(0.01)\n",
        encoding="utf-8",
    )
    return parent


def test_cancel_by_run_id_kills_process_tree_within_5s_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """取消持续输出并带子进程的运行：5 秒内父子进程全退出、输出受限、重复取消安全。"""
    pid_file = tmp_path / "pids.txt"
    parent_script = _write_spawner_script(tmp_path, pid_file)
    exe = LocalExecutor()
    run_id = "run-cancel-tree"
    result_box: dict[str, ExecutionResult] = {}

    def _worker() -> None:
        result_box["res"] = exe.execute(
            ExecutionRequest(
                command=f'"{sys.executable}" "{parent_script}"',
                workspace_root=tmp_path,
                limits=ExecutionLimits(timeout_sec=30.0, max_output_chars=1024),
                run_id=run_id,
                skip_policy_check=True,
            ),
            settings=_local_settings(tmp_path),
        )

    th = threading.Thread(target=_worker, daemon=True)
    th.start()

    assert _wait_until(lambda: pid_file.exists() and "," in pid_file.read_text(encoding="utf-8"), timeout=5.0)
    parent_pid, child_pid = (
        int(x) for x in pid_file.read_text(encoding="utf-8").strip().split(",")
    )
    assert _is_pid_alive(parent_pid)
    assert _is_pid_alive(child_pid)

    t_cancel = time.monotonic()
    first_hits = cancel_execution_run(run_id)
    # 重复取消必须幂等且不抛异常
    cancel_execution_run(run_id)
    cancel_execution_run(run_id)
    th.join(timeout=5.0)
    elapsed = time.monotonic() - t_cancel

    assert first_hits >= 1
    assert not th.is_alive(), "cancelled execution thread did not exit within 5s"
    assert elapsed < 5.0

    # 父进程与孙子进程均须彻底退出无残留
    assert _wait_until(
        lambda: (not _is_pid_alive(parent_pid)) and (not _is_pid_alive(child_pid)),
        timeout=3.0,
    ), f"orphan process survived cancellation: parent={parent_pid}, child={child_pid}"

    res = result_box["res"]
    assert res.exit_reason == ExitReason.CANCELLED
    assert res.timed_out is False
    # 输出仍受 max_output_chars 约束（含取消尾部说明留小余量）
    assert len(res.stdout) <= 1024
    assert len(res.stderr) <= 1024 + 64
    assert get_process_registry().active_count(run_id) == 0


# ---------------------------------------------------------------------------
# 4. 多 run_id 并发隔离：取消 A 不影响正在运行的 B
# ---------------------------------------------------------------------------


def test_cancel_one_run_id_does_not_affect_concurrent_other_run(tmp_path: Path) -> None:
    """取消 run_A 时，同时执行的 run_B 完全不受干扰并正常完成。"""
    pid_file_a = tmp_path / "pids_a.txt"
    script_a = _write_spawner_script(tmp_path, pid_file_a)

    script_b = tmp_path / "healthy_b.py"
    marker_b = tmp_path / "b_started.flag"
    script_b.write_text(
        "import pathlib, sys, time\n"
        f"pathlib.Path({str(marker_b)!r}).write_text('started', encoding='utf-8')\n"
        "for i in range(10):\n"
        "    print(f'b-step-{i}', flush=True)\n"
        "    time.sleep(0.08)\n"
        "print('RUN_B_COMPLETED_OK', flush=True)\n",
        encoding="utf-8",
    )

    exe = LocalExecutor()
    results: dict[str, ExecutionResult] = {}

    def _run_a() -> None:
        results["A"] = exe.execute(
            ExecutionRequest(
                command=f'"{sys.executable}" "{script_a}"',
                workspace_root=tmp_path,
                limits=ExecutionLimits(timeout_sec=30.0, max_output_chars=1024),
                run_id="run-A",
                skip_policy_check=True,
            ),
            settings=_local_settings(tmp_path, path_lock=False),
        )

    def _run_b() -> None:
        results["B"] = exe.execute(
            ExecutionRequest(
                command=f'"{sys.executable}" "{script_b}"',
                workspace_root=tmp_path,
                limits=ExecutionLimits(timeout_sec=15.0, max_output_chars=4096),
                run_id="run-B",
                skip_policy_check=True,
            ),
            settings=_local_settings(tmp_path, path_lock=False),
        )

    ta = threading.Thread(target=_run_a, daemon=True)
    tb = threading.Thread(target=_run_b, daemon=True)
    ta.start()
    tb.start()

    assert _wait_until(
        lambda: pid_file_a.exists() and "," in pid_file_a.read_text(encoding="utf-8") and marker_b.exists(),
        timeout=5.0,
    )
    parent_a, child_a = (
        int(x) for x in pid_file_a.read_text(encoding="utf-8").strip().split(",")
    )

    cancel_execution_run("run-A")
    cancel_execution_run("run-A")

    ta.join(timeout=5.0)
    tb.join(timeout=10.0)

    assert not ta.is_alive() and not tb.is_alive()
    assert results["A"].exit_reason == ExitReason.CANCELLED
    assert _wait_until(
        lambda: (not _is_pid_alive(parent_a)) and (not _is_pid_alive(child_a)),
        timeout=3.0,
    )

    res_b = results["B"]
    assert res_b.ok is True
    assert res_b.exit_code == 0
    assert res_b.exit_reason == ExitReason.COMPLETED
    assert "RUN_B_COMPLETED_OK" in res_b.stdout
    assert get_process_registry().active_count() == 0


# ---------------------------------------------------------------------------
# 5. 与 app.runtime.cancel_registry 端到端联动（/agent/cancel -> 杀进程树 + 预取消不启动）
# ---------------------------------------------------------------------------


def test_cancel_registry_request_cancel_kills_active_shell_and_skips_pre_cancelled(
    tmp_path: Path, monkeypatch
) -> None:
    """request_cancel 联动强杀活跃子进程；已被取消的 run_id 再次发起命令不启动进程。"""
    pid_file = tmp_path / "rt_pids.txt"
    parent_script = _write_spawner_script(tmp_path, pid_file)
    exe = LocalExecutor()
    begin_run("thread-rt-1", "run-rt-1")
    box: dict[str, ExecutionResult] = {}

    def _worker() -> None:
        box["res"] = exe.execute(
            ExecutionRequest(
                command=f'"{sys.executable}" "{parent_script}"',
                workspace_root=tmp_path,
                limits=ExecutionLimits(timeout_sec=30.0, max_output_chars=1024),
                run_id="run-rt-1",
                skip_policy_check=True,
            ),
            settings=_local_settings(tmp_path),
        )

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    assert _wait_until(lambda: pid_file.exists() and "," in pid_file.read_text(encoding="utf-8"), timeout=5.0)
    p_pid, c_pid = (int(x) for x in pid_file.read_text(encoding="utf-8").strip().split(","))

    assert request_cancel("thread-rt-1", run_id="run-rt-1") is True
    th.join(timeout=5.0)
    assert not th.is_alive()
    assert box["res"].exit_reason == ExitReason.CANCELLED
    assert _wait_until(lambda: (not _is_pid_alive(p_pid)) and (not _is_pid_alive(c_pid)), timeout=3.0)

    # 已被取消的 run_id 再次调用：绝不启动 Popen，直接返回 CANCELLED
    popen_calls = 0

    def _forbid_popen(*args, **kwargs):
        nonlocal popen_calls
        popen_calls += 1
        raise AssertionError("pre-cancelled run_id must not spawn a subprocess")

    monkeypatch.setattr(subprocess, "Popen", _forbid_popen)
    res_again = exe.execute(
        ExecutionRequest(
            command="echo should-not-run",
            workspace_root=tmp_path,
            run_id="run-rt-1",
            skip_policy_check=True,
        ),
        settings=_local_settings(tmp_path),
    )
    assert res_again.exit_reason == ExitReason.CANCELLED
    assert popen_calls == 0

    # clear_execution_cancel 后允许复用 run_id
    clear_execution_cancel("run-rt-1")


# ---------------------------------------------------------------------------
# 6. DockerSandboxRunner 取消时触发容器强清 docker rm -f 且无残留句柄
# ---------------------------------------------------------------------------


def test_docker_sandbox_cancel_triggers_container_rm_f_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    """容器沙箱在取消时立即触发 docker rm -f <container_name> 并清空注册句柄。"""
    rm_calls: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda _bin: "/usr/bin/docker")

    def _fake_subprocess_run(cmd, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["docker", "info"]:
            return SimpleNamespace(returncode=0, stdout="27.0.0\n", stderr="")
        if isinstance(cmd, list) and cmd[:2] == ["docker", "rm"]:
            rm_calls.append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_subprocess_run)

    # 用真实 Python 长休眠进程代替 docker run，使 Popen + 进程树终止 + cleanup_fn 全链路真跑
    from app.execution import docker_runner as _dr

    real_build = _dr.build_docker_run_args
    captured_names: list[str] = []

    def _fake_build_args(**kwargs):
        _ = real_build(**kwargs)  # 仍验证真实安全参数构造无报错
        captured_names.append(kwargs["container_name"])
        return [sys.executable, "-c", "import time; print('sbx-up', flush=True); time.sleep(20)"]

    monkeypatch.setattr(_dr, "build_docker_run_args", _fake_build_args)

    s = Settings(
        workspace_root=str(tmp_path),
        execution_backend="isolated",
        tool_path_lock=False,
    )
    exe = IsolatedExecutor(runner=DockerSandboxRunner(settings=s))
    box: dict[str, ExecutionResult] = {}

    def _worker() -> None:
        box["res"] = exe.execute(
            ExecutionRequest(
                command="echo sandbox-long",
                workspace_root=tmp_path,
                limits=ExecutionLimits(timeout_sec=20.0, max_output_chars=1024),
                run_id="run-sbx-cancel",
                skip_policy_check=True,
            ),
            settings=s,
        )

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    assert _wait_until(
        lambda: get_process_registry().active_count("run-sbx-cancel") == 1,
        timeout=5.0,
    )
    cancel_execution_run("run-sbx-cancel")
    th.join(timeout=5.0)

    assert not th.is_alive()
    assert box["res"].exit_reason == ExitReason.CANCELLED
    assert get_process_registry().active_count("run-sbx-cancel") == 0
    assert len(captured_names) == 1
    assert any(
        cmd[:3] == ["docker", "rm", "-f"] and cmd[3] == captured_names[0]
        for cmd in rm_calls
    ), f"expected docker rm -f {captured_names[0]}, got {rm_calls}"
