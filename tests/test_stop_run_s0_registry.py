"""STOP-RUN S0：cancel_registry 旗标行为。"""

from __future__ import annotations

import app.runtime.cancel_registry as reg


def setup_function() -> None:
    """每个用例前清空注册表。"""
    reg.reset_cancel_registry_for_tests()


def test_clear_then_not_cancelled():
    """开跑 clear 后应为未取消。"""
    reg.clear_cancel("t1")
    assert reg.is_cancelled("t1") is False


def test_request_cancel_sets_flag():
    """request_cancel 后 is_cancelled 为 True。"""
    reg.clear_cancel("t2")
    assert reg.request_cancel("t2") is True
    assert reg.is_cancelled("t2") is True


def test_request_cancel_without_prior_clear():
    """未 clear 也可 request（幂等置位）。"""
    assert reg.request_cancel("orphan") is True
    assert reg.is_cancelled("orphan") is True


def test_clear_after_cancel_resets():
    """再次 clear 应去掉取消态，便于同 tid 下一轮开跑。"""
    reg.request_cancel("t3")
    assert reg.is_cancelled("t3") is True
    reg.clear_cancel("t3")
    assert reg.is_cancelled("t3") is False


def test_empty_thread_id_ignored():
    """空 thread_id 不置位、不视为已取消。"""
    assert reg.request_cancel("") is False
    assert reg.request_cancel("   ") is False
    assert reg.is_cancelled("") is False


def test_threads_isolated():
    """不同 thread_id 旗标互不影响。"""
    reg.clear_cancel("a")
    reg.clear_cancel("b")
    reg.request_cancel("a")
    assert reg.is_cancelled("a") is True
    assert reg.is_cancelled("b") is False
