"""STEP-STOP T0：瞬时故障分类不误伤业务词 timeout；无测试文件仓库的收尾门禁。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from app.evaluation import classify_tool_outcome, retry_transient_tool_messages
from app.evaluation.verify_task import verify_edit_evidence

# 取自 2026-12-20 config_and_code 评测日志的真实输出形状
_READ_CLIENT = (
    "file=client.py lines=1-22 of 22\n"
    "def load_config(path):\n"
    "    cfg = json.load(open(path))\n"
    "    cfg.setdefault(\"timeout\", 5)\n"
    "    return cfg\n"
)
_GREP_TIMEOUT = "matches=1 pattern='timeout' path=. glob='*'\nclient.py:3:    cfg.setdefault(\"timeout\", 5)"
_SHELL_OK_WITH_TIMEOUT = (
    "ok exit_code=0 timed_out=false cwd=. command='python -c \"import client; "
    "print(client.load_config(\\'config.json\\'))\"'\n--- stdout ---\n"
    "{'base_url': 'https://api.example.com', 'retries': 3, 'timeout': 10}\n"
)
_PYTEST_NO_TESTS = (
    "ok exit_code=5 timed_out=false cwd=. command='python -m pytest -q'\n"
    "--- stdout ---\n\nno tests ran in 0.01s\n\n--- stderr ---\n(empty)"
)


# ---------- ① classify_tool_outcome ----------


def test_local_fs_success_with_timeout_word_is_ok() -> None:
    """read_file / grep 读到含 timeout 的源码是成功结果，不是网络超时。"""
    assert classify_tool_outcome(_READ_CLIENT, "read_file") == "ok"
    assert classify_tool_outcome(_GREP_TIMEOUT, "grep") == "ok"


def test_shell_exit_zero_with_timeout_word_is_ok() -> None:
    """run_shell exit_code=0 时输出里有 timeout 也判 ok（不传工具名同样成立）。"""
    assert classify_tool_outcome(_SHELL_OK_WITH_TIMEOUT, "run_shell") == "ok"
    assert classify_tool_outcome(_SHELL_OK_WITH_TIMEOUT) == "ok"


def test_shell_failure_mentioning_timeout_is_logic() -> None:
    """测试失败输出里出现 timeout 测试名：是业务失败（logic），不触发重试。"""
    text = (
        "ok exit_code=1 timed_out=false cwd=. command='python -m pytest -q'\n"
        "FAILED tests/test_client.py::test_default_timeout - assert 3 == 5\n"
    )
    assert classify_tool_outcome(text, "run_shell") == "logic"


def test_shell_real_network_failure_still_transient() -> None:
    """shell 非 0 且是明确网络故障 / shell 自身超时 → 仍是 transient。"""
    assert (
        classify_tool_outcome(
            "ok exit_code=1 timed_out=false command='pip install x'\nConnection reset by peer",
            "run_shell",
        )
        == "transient"
    )
    assert classify_tool_outcome("ok exit_code=-1 timed_out=true\n...", "run_shell") == "transient"


def test_local_fs_error_head_decides() -> None:
    """本地文件工具失败时只看错误头：普通错误 logic，超时类错误头 transient。"""
    assert classify_tool_outcome("error: path does not exist: timeout.py", "read_file") == "logic"
    assert classify_tool_outcome("error: TimeoutError: disk busy", "read_file") == "transient"


def test_retry_does_not_rewrite_successful_read() -> None:
    """重试层不再把成功的 read_file 改写成 'error: transient retries exhausted'。"""
    calls = {"n": 0}

    @tool
    def read_file(path: str) -> str:
        """Fake read_file."""
        calls["n"] += 1
        return _READ_CLIENT

    ai = AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {"path": "client.py"}, "id": "r1", "type": "tool_call"}],
    )
    msg = ToolMessage(content=_READ_CLIENT, tool_call_id="r1", name="read_file")
    out, logs = retry_transient_tool_messages(prior_messages=[ai], tool_messages=[msg], tools=[read_file])
    assert out[0].content == _READ_CLIENT
    assert calls["n"] == 0
    assert logs == []


# ---------- ② verify_edit_evidence：无测试文件仓库 ----------


def _tool(name: str, content: str, call_id: str) -> ToolMessage:
    """构造带工具名的 ToolMessage。"""
    return ToolMessage(content=content, tool_call_id=call_id, name=name)


def _write_ok() -> ToolMessage:
    return _tool("write_file", "ok path=lru.py bytes=1405 backup=none", "w1")


_TASK = "按 docstring 实现 LRUCache。可用 run_shell 跑 `python -m pytest -q` 自检"


def test_no_test_files_pytest_exit5_then_manual_run_passes(tmp_path: Path) -> None:
    """复现 implement_stub_class：pytest exit 5 + python -c 通过 → 放行，不再死锁。"""
    manual = _tool(
        "run_shell",
        "ok exit_code=0 timed_out=false cwd=. command='python -c \"from lru import LRUCache; "
        "c=LRUCache(2); c.put(1,1); assert c.get(1)==1\"'\n--- stdout ---\n",
        "s2",
    )
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), _write_ok(), _tool("run_shell", _PYTEST_NO_TESTS, "s1"), manual],
        tmp_path,
        task_text=_TASK,
    )
    assert result.passed
    assert any("manual run ok" in c for c in result.checks)


def test_no_test_files_only_pytest_exit5_blocks_with_manual_hint(tmp_path: Path) -> None:
    """只有 pytest exit 5、没有手动执行 → 拦下，但提示用 python -c 验证而不是重跑 pytest。"""
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), _write_ok(), _tool("run_shell", _PYTEST_NO_TESTS, "s1")],
        tmp_path,
        task_text=_TASK,
    )
    assert not result.passed
    assert "no test files" in result.reason
    assert "python -c" in result.reason
    assert "did not pass" not in result.reason


def test_no_test_files_cat_is_not_verification(tmp_path: Path) -> None:
    """cat / ls 这类不执行代码的命令 exit 0 不算手动验证。"""
    cat = _tool("run_shell", "ok exit_code=0 timed_out=false cwd=. command='cat lru.py'\n...", "s2")
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), _write_ok(), _tool("run_shell", _PYTEST_NO_TESTS, "s1"), cat],
        tmp_path,
        task_text=_TASK,
    )
    assert not result.passed


def test_manual_run_before_last_write_does_not_count(tmp_path: Path) -> None:
    """手动验证发生在最后一次写入之前 → 不算。"""
    manual = _tool("run_shell", "ok exit_code=0 timed_out=false cwd=. command='python -c \"import lru\"'", "s0")
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), manual, _write_ok()],
        tmp_path,
        task_text=_TASK,
    )
    assert not result.passed


def test_with_test_files_exit5_stays_strict(tmp_path: Path) -> None:
    """工作区有测试文件时标准不变：pytest exit 5 + 手动执行通过仍被拦。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_lru.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    manual = _tool("run_shell", "ok exit_code=0 timed_out=false cwd=. command='python -c \"import lru\"'", "s2")
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), _write_ok(), _tool("run_shell", _PYTEST_NO_TESTS, "s1"), manual],
        tmp_path,
        task_text=_TASK,
    )
    assert not result.passed
    assert "did not pass" in result.reason


def test_no_test_files_real_pytest_failure_still_blocks(tmp_path: Path) -> None:
    """没找到测试文件但 pytest 报了真实失败（exit 1，测试可能在更深目录）→ 照旧拦下并附输出。"""
    failed = _tool(
        "run_shell",
        "ok exit_code=1 timed_out=false cwd=. command='python -m pytest -q'\nFAILED pkg/tests/test_a.py::t TAIL_MARK",
        "s1",
    )
    manual = _tool("run_shell", "ok exit_code=0 timed_out=false cwd=. command='python -c \"import lru\"'", "s2")
    result = verify_edit_evidence(
        [HumanMessage(content=_TASK), _write_ok(), failed, manual],
        tmp_path,
        task_text=_TASK,
    )
    assert not result.passed
    assert "TAIL_MARK" in result.reason
