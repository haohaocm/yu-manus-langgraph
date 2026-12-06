"""RUN-ID R1：cancel_registry 按 run 隔离。"""

from __future__ import annotations

import app.runtime.cancel_registry as reg


def setup_function() -> None:
    """每个用例前清空注册表。"""
    reg.reset_cancel_registry_for_tests()


def test_begin_run_not_cancelled():
    """begin_run 后本轮未取消。"""
    reg.begin_run("t1", "r1")
    assert reg.is_cancelled(run_id="r1") is False
    assert reg.is_cancelled("t1") is False
    assert reg.active_run_id("t1") == "r1"


def test_cancel_run_a_does_not_affect_run_b_same_thread():
    """同 thread 切换活跃后，取消旧 run 不影响新活跃 run。"""
    reg.begin_run("t", "run-a")
    reg.begin_run("t", "run-b")
    assert reg.request_cancel(run_id="run-a") is True
    assert reg.is_cancelled(run_id="run-a") is True
    assert reg.is_cancelled(run_id="run-b") is False
    assert reg.is_cancelled("t") is False


def test_cancel_by_thread_hits_active_run():
    """只传 thread_id 时取消当前活跃 run。"""
    reg.begin_run("t", "run-x")
    reg.begin_run("t", "run-y")
    assert reg.request_cancel("t") is True
    assert reg.is_cancelled(run_id="run-y") is True
    assert reg.is_cancelled(run_id="run-x") is False


def test_cancel_different_threads_isolated():
    """不同 thread 的 run 互不影响。"""
    reg.begin_run("ta", "ra")
    reg.begin_run("tb", "rb")
    reg.request_cancel(run_id="ra")
    assert reg.is_cancelled("ta") is True
    assert reg.is_cancelled("tb") is False
