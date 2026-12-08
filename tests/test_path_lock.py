"""S5：路径读写锁互斥单测。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from app.tools.fs_tools import list_dir_entries, read_file_text
from app.tools.fs_write import write_text_safe
from app.tools.path_lock import PathLockRegistry, locked_read, locked_shell, locked_write
from app.tools.shell_tools import run_shell_safe


@pytest.fixture()
def lock_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """强制开启 TOOL_PATH_LOCK。"""
    monkeypatch.setenv("TOOL_PATH_LOCK", "true")
    get_settings = __import__("app.config", fromlist=["get_settings"]).get_settings
    get_settings.cache_clear()


def test_same_path_writes_serialize(tmp_path: Path, lock_on: None) -> None:
    """两线程写同一文件：执行区间不重叠。"""
    target = tmp_path / "a.txt"
    target.write_text("0", encoding="utf-8")
    order: list[str] = []
    barrier = threading.Barrier(2)

    def writer(tag: str) -> None:
        barrier.wait()
        with locked_write([target]):
            order.append(f"{tag}-enter")
            time.sleep(0.05)
            order.append(f"{tag}-exit")

    t1 = threading.Thread(target=writer, args=("w1",))
    t2 = threading.Thread(target=writer, args=("w2",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert order in (
        ["w1-enter", "w1-exit", "w2-enter", "w2-exit"],
        ["w2-enter", "w2-exit", "w1-enter", "w1-exit"],
    )


def test_reads_can_overlap(tmp_path: Path, lock_on: None) -> None:
    """两读可同时持锁（共享读）。"""
    target = tmp_path / "r.txt"
    target.write_text("x", encoding="utf-8")
    both_inside = threading.Event()
    entered = 0
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def reader() -> None:
        nonlocal entered
        barrier.wait()
        with locked_read([target]):
            with lock:
                entered += 1
                if entered == 2:
                    both_inside.set()
            time.sleep(0.08)

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert both_inside.is_set()


def test_write_blocks_read(tmp_path: Path, lock_on: None) -> None:
    """写持锁期间读等待。"""
    target = tmp_path / "rw.txt"
    target.write_text("v", encoding="utf-8")
    timeline: list[str] = []
    write_started = threading.Event()

    def writer() -> None:
        with locked_write([target]):
            timeline.append("w-enter")
            write_started.set()
            time.sleep(0.08)
            timeline.append("w-exit")

    def reader() -> None:
        write_started.wait(timeout=2)
        time.sleep(0.01)  # 确保读在写已进入后发起
        with locked_read([target]):
            timeline.append("r-enter")
            timeline.append("r-exit")

    tw = threading.Thread(target=writer)
    tr = threading.Thread(target=reader)
    tw.start()
    tr.start()
    tw.join(timeout=5)
    tr.join(timeout=5)
    assert timeline == ["w-enter", "w-exit", "r-enter", "r-exit"]


def test_shell_blocks_fs_write(tmp_path: Path, lock_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """shell 独占闸期间 FS 写等待。"""
    target = tmp_path / "s.txt"
    target.write_text("before", encoding="utf-8")
    timeline: list[str] = []
    shell_in = threading.Event()

    def shell_holder() -> None:
        with locked_shell():
            timeline.append("shell-enter")
            shell_in.set()
            time.sleep(0.08)
            timeline.append("shell-exit")

    def fs_writer() -> None:
        shell_in.wait(timeout=2)
        time.sleep(0.01)
        with locked_write([target]):
            timeline.append("fs-enter")
            timeline.append("fs-exit")

    ts = threading.Thread(target=shell_holder)
    tf = threading.Thread(target=fs_writer)
    ts.start()
    tf.start()
    ts.join(timeout=5)
    tf.join(timeout=5)
    assert timeline == ["shell-enter", "shell-exit", "fs-enter", "fs-exit"]


def test_fs_tools_honor_lock_via_write(
    tmp_path: Path, lock_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """外层写锁占住时，read_file_text 入口阻塞至释放。"""
    f = tmp_path / "real.txt"
    f.write_text("start", encoding="utf-8")
    order: list[str] = []
    hold = threading.Event()

    def holder() -> None:
        with locked_write([f]):
            order.append("hold-enter")
            hold.set()
            time.sleep(0.1)
            order.append("hold-exit")

    def reader() -> None:
        hold.wait(timeout=2)
        time.sleep(0.01)
        read_file_text("real.txt", root=tmp_path)
        order.append("read-done")

    t1 = threading.Thread(target=holder)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert order == ["hold-enter", "hold-exit", "read-done"]
    listing = list_dir_entries(".", root=tmp_path)
    assert "real.txt" in listing
    assert write_text_safe("real.txt", "ok2", root=tmp_path).startswith("ok")
    out = run_shell_safe("echo hi", working_directory=".", root=tmp_path)
    assert "exit_code=" in out


def test_lock_disabled_passthrough(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """TOOL_PATH_LOCK=false 时上下文立即放行。"""
    monkeypatch.setenv("TOOL_PATH_LOCK", "false")
    get_settings = __import__("app.config", fromlist=["get_settings"]).get_settings
    get_settings.cache_clear()
    p = tmp_path / "x.txt"
    with locked_write([p]):
        pass
    with locked_read([p]):
        pass
    with locked_shell():
        pass


def test_registry_sorted_multi_path_no_deadlock() -> None:
    """多路径按排序加锁，两线程交叉顺序不互相卡死。"""
    reg = PathLockRegistry()
    a, b = Path("/tmp/lock_a"), Path("/tmp/lock_b")
    done = []

    def one() -> None:
        with reg.acquire_write([a, b]):
            done.append(1)
            time.sleep(0.02)

    def two() -> None:
        with reg.acquire_write([b, a]):
            done.append(2)
            time.sleep(0.02)

    t1 = threading.Thread(target=one)
    t2 = threading.Thread(target=two)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert sorted(done) == [1, 2]
