"""VERIFY-GATE T0～T1：str_replace 未命中提示与改代码类收尾证据门禁。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.evaluation.verify_task import verify_edit_evidence
from app.graph.nodes import make_verify_task_node
from app.tools.fs_write import str_replace_safe
from evals.eng.runner import extract_metrics


# ---------- T0：str_replace 没命中时提示先读文件并给出最接近行 ----------


def test_str_replace_not_found_suggests_read_and_closest_line(tmp_path: Path) -> None:
    """old 猜错时错误里提示 read_file，并指出最接近行及原文。"""
    text = (
        "def paginate(items, page_size):\n"
        "    pages = []\n"
        "    for start in range(0, len(items) - page_size, page_size):\n"
        "        pages.append(items[start:start + page_size])\n"
    )
    (tmp_path / "pager.py").write_text(text, encoding="utf-8")
    old = "    for start in range(0, len(items) - page_siz, page_size):\n"
    out = str_replace_safe("pager.py", old, "x", root=tmp_path, backup=False)
    assert out.startswith("error: old text not found in pager.py")
    assert "read_file" in out
    assert "copy old verbatim" in out
    assert "closest line 3:" in out
    assert "range(0, len(items) - page_size, page_size)" in out


def test_str_replace_not_found_empty_file_has_no_closest_line(tmp_path: Path) -> None:
    """空文件没有可比行时，只提示先读文件，不附最接近行。"""
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    out = str_replace_safe("empty.txt", "nope", "x", root=tmp_path, backup=False)
    assert "read_file" in out
    assert "closest line" not in out


# ---------- T1：verify_edit_evidence 纯函数 ----------


def _tool(name: str, content: str, call_id: str) -> ToolMessage:
    """构造带工具名的 ToolMessage。"""
    return ToolMessage(content=content, tool_call_id=call_id, name=name)


def _write_ok(call_id: str = "w1") -> ToolMessage:
    return _tool("str_replace", "ok path=pager.py replacements=1", call_id)


def _shell(content: str, call_id: str = "s1") -> ToolMessage:
    return _tool("run_shell", content, call_id)


def test_edit_evidence_requires_successful_write(tmp_path: Path) -> None:
    """本轮没有成功写入 → 失败，并说明缺什么。"""
    result = verify_edit_evidence(
        [HumanMessage(content="修分页")],
        tmp_path,
        task_text="修复分页",
    )
    assert not result.passed
    assert "no successful write" in result.reason


def test_edit_evidence_write_only_passes_when_no_tests_anywhere(tmp_path: Path) -> None:
    """工作区无测试且题面不提测试时，有成功写入即通过。"""
    result = verify_edit_evidence(
        [HumanMessage(content="改文案"), _write_ok()],
        tmp_path,
        task_text="改 README 文案",
    )
    assert result.passed
    assert "tests:not required" in result.checks


def test_edit_evidence_requires_test_after_last_write(tmp_path: Path) -> None:
    """工作区有测试时，写入后没跑测试 → 失败；跑在写入前的测试不算。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_pager.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    before = verify_edit_evidence(
        [
            _shell("ok exit_code=0 command='python -m pytest -q'\n1 passed", "s0"),
            _write_ok(),
        ],
        tmp_path,
        task_text="修分页",
    )
    assert not before.passed
    assert "no test command ran after the last write" in before.reason


def test_edit_evidence_passes_with_post_write_green_tests(tmp_path: Path) -> None:
    """最后一次写入后测试 exit_code=0 → 通过。"""
    result = verify_edit_evidence(
        [
            _write_ok(),
            _shell("ok exit_code=0 command='python -m pytest -q'\n--- stdout ---\n1 passed"),
        ],
        tmp_path,
        task_text="修复后跑 pytest",
    )
    assert result.passed


def test_edit_evidence_failed_tests_include_tail(tmp_path: Path) -> None:
    """写入后测试失败 → 失败，且原因带最后一次测试输出的末尾行。"""
    lines = [f"line-{i}" for i in range(20)] + ["FAILED test_pager.py::test_last UNIQUE_TAIL"]
    content = "ok exit_code=1 command='python -m pytest -q'\n" + "\n".join(lines)
    result = verify_edit_evidence(
        [_write_ok(), _shell(content)],
        tmp_path,
        task_text="修复后跑 pytest",
    )
    assert not result.passed
    assert "UNIQUE_TAIL" in result.reason
    assert "tests:failed after last write" in result.checks


# ---------- T1：make_verify_task_node 接入 ----------


def _env(monkeypatch, tmp_path: Path, **extra: str) -> None:
    """离线环境：工作区指向 tmp_path，旧计划门禁关，新证据门禁按 extra 设置。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("PLAN_VERIFY_TASK_ENABLED", "false")
    monkeypatch.setenv("MCP_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _node_state(messages: list, *, task_type: str = "edit", blocks: int = 0) -> dict:
    """最小 verify_task 节点输入状态。"""
    return {
        "messages": messages,
        "status": "completed",
        "end_reason": "",
        "step_logs": [],
        "task_type": task_type,
        "query_rewrite_text": "修复 pager.py 并跑 pytest",
        "edit_gate_blocks": blocks,
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
    }


def test_node_blocks_edit_without_write(tmp_path: Path, monkeypatch) -> None:
    """edit 无成功写入：挡回收尾（status=running），计数 +1，并回喂原因。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state([HumanMessage(content="修 pager"), AIMessage(content="已修好")])
        )
        assert out["status"] == "running"
        assert out["edit_gate_blocks"] == 1
        assert out["last_task_verify"]["passed"] is False
        assert "no successful write" in out["messages"][0].content
    finally:
        get_settings.cache_clear()


def test_node_passes_edit_with_write_and_green_tests(tmp_path: Path, monkeypatch) -> None:
    """edit 有写入且写入后测试通过 → 放行 summarize。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [
                    HumanMessage(content="修 pager 并跑 pytest"),
                    _write_ok(),
                    _shell("ok exit_code=0 command='python -m pytest -q'\n1 passed"),
                ]
            )
        )
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
    finally:
        get_settings.cache_clear()


def test_node_only_looks_at_current_turn(tmp_path: Path, monkeypatch) -> None:
    """上一轮的成功写入不算本轮证据：新一轮没写入仍被挡。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [
                    HumanMessage(content="上一轮的问题"),
                    _write_ok("w-old"),
                    HumanMessage(content="这一轮只问解释"),
                    AIMessage(content="解释完了"),
                ],
                task_type="edit",
            )
        )
        assert out["status"] == "running"
        assert out["edit_gate_blocks"] == 1
    finally:
        get_settings.cache_clear()


def test_node_does_not_block_qa(tmp_path: Path, monkeypatch) -> None:
    """qa 类任务没有写入要求，不受证据门禁影响。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [HumanMessage(content="为什么？"), AIMessage(content="因为……")],
                task_type="qa",
            )
        )
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
    finally:
        get_settings.cache_clear()


def test_node_waives_after_max_blocks(tmp_path: Path, monkeypatch) -> None:
    """同一轮已挡满 2 次：放行收尾，但在 end_reason 标注未通过自检。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state([HumanMessage(content="修 pager")], blocks=2)
        )
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
        assert "未通过自检" in out["end_reason"]
    finally:
        get_settings.cache_clear()


def test_node_switch_off_restores_old_behavior(tmp_path: Path, monkeypatch) -> None:
    """开关关闭：不查本轮写入，恢复旧行为直接放行。"""
    _env(monkeypatch, tmp_path, VERIFY_EDIT_GATE_ENABLED="false")
    try:
        out = make_verify_task_node()(_node_state([HumanMessage(content="修 pager")]))
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
        assert "edit_gate_blocks" not in out
    finally:
        get_settings.cache_clear()


def test_extract_metrics_counts_edit_gate_blocks() -> None:
    """评测指标只统计 VERIFY-GATE 的拦截回喂，不数旧计划门禁的失败消息。"""
    msgs = [
        AIMessage(content="[verify_task_failed]\nedit gate: no successful write_file/str_replace"),
        AIMessage(content="[verify_task_failed]\nedit gate: no test command ran after the last write"),
        AIMessage(content="[verify_task_failed]\nplan incomplete: index=1/2"),
        AIMessage(content="普通答复，不含 edit gate:"),
    ]
    assert extract_metrics(msgs)["edit_gate_blocks"] == 2


# ---------- S0-T2 (VERIFY-RED)：保留原始工具消息的误判回归样本 ----------


def _raw_shell_msg(
    command: str,
    *,
    exit_code: int,
    stdout: str,
    stderr: str = "(empty)",
    call_id: str,
) -> ToolMessage:
    """构造与 app/tools/shell_tools.run_shell 一致的原始 ToolMessage 回归样本。"""
    body = "\n".join(
        [
            f"ok exit_code={exit_code} timed_out=false cwd=. command={command!r}",
            "--- stdout ---",
            stdout,
            "--- stderr ---",
            stderr,
        ]
    )
    return _tool("run_shell", body, call_id)


def _raw_str_replace_msg(path: str, *, sha: str, call_id: str) -> ToolMessage:
    """构造与 app/tools/fs_write.str_replace_safe 一致的原始 ToolMessage 样本。"""
    return _tool(
        "str_replace",
        f"ok path={path} bytes=312 replacements=1 backup={path}.ca1.bak sha={sha}",
        call_id,
    )


def _raw_write_file_msg(path: str, *, sha: str, call_id: str) -> ToolMessage:
    """构造与 app/tools/fs_write.write_text_safe 一致的覆盖式写入原始样本。"""
    return _tool(
        "write_file",
        f"ok path={path} bytes=340 backup={path}.ca1.bak sha={sha}",
        call_id,
    )


def _make_repo_with_tests(tmp_path: Path) -> None:
    """在临时工作区创建含 tests/ 目录的最小 Python 项目。"""
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_pager.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )


# 保留的原始工具消息样本：写入后先跑局部退出 0，再跑全量退出 1
RAW_PARTIAL_GREEN_THEN_FULL_RED: tuple[ToolMessage, ...] = (
    _raw_str_replace_msg("pager.py", sha="111111111111", call_id="s0t2_w1"),
    _raw_shell_msg(
        "python -m pytest tests/test_pager.py -q",
        exit_code=0,
        stdout="2 passed in 0.04s",
        call_id="s0t2_s1",
    ),
    _raw_shell_msg(
        "python -m pytest -q",
        exit_code=1,
        stdout="..F\nFAILED tests/test_other.py::test_regression - AssertionError: expected 3 got 2\n1 failed, 2 passed in 0.12s",
        call_id="s0t2_s2",
    ),
)


def test_s0t2_partial_green_then_full_red_must_fail(tmp_path: Path) -> None:
    """S0-T2 核心误判：写入后先局部退出 0 再全量退出 1，不得标绿放行。"""
    _make_repo_with_tests(tmp_path)
    result = verify_edit_evidence(
        [HumanMessage(content="修复 pager.py 并跑全量测试"), *RAW_PARTIAL_GREEN_THEN_FULL_RED],
        tmp_path,
        task_text="修复 pager.py 并跑 pytest",
    )
    assert not result.passed
    assert "tests/test_other.py::test_regression" in result.reason
    assert "tests:failed after last write" in result.checks


def test_s0t2_full_red_then_partial_green_without_edit_must_fail(tmp_path: Path) -> None:
    """S0-T2 反向误判：全量退出 1 后未修改代码，仅跑局部退出 0 不得覆盖全量失败。"""
    _make_repo_with_tests(tmp_path)
    msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg(
            "python -m pytest -q",
            exit_code=1,
            stdout="FAILED tests/test_other.py::test_full_suite_red",
            call_id="s1",
        ),
        _raw_shell_msg(
            "python -m pytest tests/test_pager.py -q",
            exit_code=0,
            stdout="1 passed in 0.02s",
            call_id="s2",
        ),
    ]
    result = verify_edit_evidence(msgs, tmp_path, task_text="修复 pager.py")
    assert not result.passed
    assert "test_full_suite_red" in result.reason


def test_s0t2_same_command_rerun_turns_green_passes(tmp_path: Path) -> None:
    """同一测试命令先失败后原地重跑通过（如瞬时抖动）时允许通过。"""
    _make_repo_with_tests(tmp_path)
    msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg("python -m pytest -q", exit_code=1, stdout="1 failed", call_id="s1"),
        _raw_shell_msg("python -m pytest -q", exit_code=0, stdout="3 passed in 0.05s", call_id="s2"),
    ]
    result = verify_edit_evidence(msgs, tmp_path, task_text="修复 pager.py")
    assert result.passed


def test_s0t2_edit_after_green_test_without_retest_must_fail(tmp_path: Path) -> None:
    """修改后未复测：写入 A → 全量绿 → 再改 B 但不复测，必须拦截。"""
    _make_repo_with_tests(tmp_path)
    msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg("python -m pytest -q", exit_code=0, stdout="3 passed in 0.05s", call_id="s1"),
        _raw_str_replace_msg("pager.py", sha="222222222222", call_id="w2"),
    ]
    result = verify_edit_evidence(msgs, tmp_path, task_text="修复 pager.py")
    assert not result.passed
    assert "no test command ran after the last write" in result.reason


def test_s0t2_zero_tests_exit_zero_must_fail(tmp_path: Path) -> None:
    """零用例误判：有测试文件的仓库跑 unittest 退出 0 但 Ran 0 tests，不得当通过。"""
    _make_repo_with_tests(tmp_path)
    msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg(
            "python -m unittest discover -p 'test_nonexistent*.py'",
            exit_code=0,
            stdout="(empty)",
            stderr="----------------------------------------------------------------------\nRan 0 tests in 0.000s\n\nOK",
            call_id="s1",
        ),
    ]
    result = verify_edit_evidence(msgs, tmp_path, task_text="修复 pager.py")
    assert not result.passed
    assert "0" in result.reason or "zero" in result.reason.lower()


def test_s0t2_zero_tests_exit_5_after_partial_green_must_fail(tmp_path: Path) -> None:
    """零用例组合误判：先局部退出 0，再跑过滤无命中的 pytest（exit_code=5）不得放行。"""
    _make_repo_with_tests(tmp_path)
    msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg("python -m pytest tests/test_pager.py -q", exit_code=0, stdout="1 passed", call_id="s1"),
        _raw_shell_msg("python -m pytest -k typo_name -q", exit_code=5, stdout="no tests ran in 0.01s", call_id="s2"),
    ]
    result = verify_edit_evidence(msgs, tmp_path, task_text="修复 pager.py")
    assert not result.passed


def test_s0t2_overwrite_write_file_checked_same_as_str_replace(tmp_path: Path) -> None:
    """覆盖式写入（write_file）：先局部 0 后全量 1 拦截；未复测拦截；全量绿通过。"""
    _make_repo_with_tests(tmp_path)
    red = verify_edit_evidence(
        [
            HumanMessage(content="重写 pager.py"),
            _raw_write_file_msg("pager.py", sha="aaaaaaaaaaaa", call_id="w1"),
            _raw_shell_msg("python -m pytest tests/test_pager.py -q", exit_code=0, stdout="1 passed", call_id="s1"),
            _raw_shell_msg("python -m pytest -q", exit_code=1, stdout="FAILED tests/test_all.py::test_x", call_id="s2"),
        ],
        tmp_path,
        task_text="重写 pager.py",
    )
    assert not red.passed

    stale = verify_edit_evidence(
        [
            HumanMessage(content="重写 pager.py"),
            _raw_write_file_msg("pager.py", sha="aaaaaaaaaaaa", call_id="w1"),
            _raw_shell_msg("python -m pytest -q", exit_code=0, stdout="3 passed", call_id="s1"),
            _raw_write_file_msg("pager.py", sha="bbbbbbbbbbbb", call_id="w2"),
        ],
        tmp_path,
        task_text="重写 pager.py",
    )
    assert not stale.passed

    green = verify_edit_evidence(
        [
            HumanMessage(content="重写 pager.py"),
            _raw_write_file_msg("pager.py", sha="bbbbbbbbbbbb", call_id="w2"),
            _raw_shell_msg("python -m pytest -q", exit_code=0, stdout="3 passed in 0.04s", call_id="s2"),
        ],
        tmp_path,
        task_text="重写 pager.py",
    )
    assert green.passed


def test_s0t2_explain_only_task_not_blocked_even_with_tests_in_repo(
    tmp_path: Path, monkeypatch
) -> None:
    """纯解释任务：即使仓库里存在 tests/，不改文件、不跑测试也应直接放行。"""
    _make_repo_with_tests(tmp_path)
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [
                    HumanMessage(content="只读解释 pager.py 的分页逻辑，不要修改任何文件"),
                    _tool("read_file", "file=pager.py lines=1-10 of 10 sha=1234567890ab\n...", "r1"),
                    AIMessage(content="pager.py 使用切片按 page_size 分页。"),
                ],
                task_type="qa",
            )
        )
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
    finally:
        get_settings.cache_clear()


# ---------- S0-T3 VERIFY-PROOF 绑定验证版本验收回归 ----------


def _make_runnable_pytest_repo(root: Path) -> None:
    """构造可真实运行 pytest 的临时工作区（含两个测试文件，便于测局部/全量与 Shell 改写）。"""
    (root / "pager.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    tdir = root / "tests"
    tdir.mkdir(exist_ok=True)
    (tdir / "test_pager.py").write_text(
        "from pager import add\n\ndef test_add_basic():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    (tdir / "test_extra.py").write_text(
        "from pager import add\n\ndef test_add_zero():\n    assert add(0, 5) == 5\n",
        encoding="utf-8",
    )


def _run_tools_step(tools_node, history: list, tool_calls: list[dict]) -> list:
    """以与图运行一致的方式驱动 tools_node，并返回新追加的 AIMessage + ToolMessage。"""
    ai = AIMessage(content="", tool_calls=tool_calls)
    state = {
        "messages": [*history, ai],
        "plan": None,
        "status": "running",
        "step_count": 1,
        "max_steps": 12,
    }
    out = tools_node(state)
    return [ai, *list(out.get("messages") or [])]


def test_s0t3_tools_node_attaches_structured_proof_for_file_shell_and_mcp(
    tmp_path: Path, monkeypatch
) -> None:
    """S0-T3 工具层结构化证据：覆盖文件写、Shell 与 MCP（只读与写）全部必需字段。"""
    import sys
    from langchain_core.tools import tool as lc_tool
    from app.evaluation.proof import PROOF_KWARG_KEY
    from app.graph.nodes import make_tools_node
    from app.tools.fs_tools import read_file
    from app.tools.fs_write import write_file
    from app.tools.shell_tools import run_shell

    @lc_tool
    def mcp_list_tools(server: str = "") -> str:
        """只读列举 MCP 工具。"""
        return '{"tools": ["get_weather", "update_record"]}'

    @lc_tool
    def mcp_call(name: str, arguments_json: str = "{}") -> str:
        """模拟执行 MCP 工具。"""
        return f'{{"ok": true, "called": "{name}"}}'

    _make_runnable_pytest_repo(tmp_path)
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")
    get_settings.cache_clear()
    try:
        tools_node = make_tools_node([read_file, write_file, run_shell, mcp_list_tools, mcp_call])
        history: list = [HumanMessage(content="更新 pager.py 并跑测试")]

        # 0) 先读后改（遵循 RBE 门禁）
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "c_read", "name": "read_file", "args": {"path": "pager.py"}}],
            )
        )

        # 1) 文件写入工具
        step1 = _run_tools_step(
            tools_node,
            history,
            [
                {
                    "id": "c_write",
                    "name": "write_file",
                    "args": {
                        "path": "pager.py",
                        "content": "def add(a: int, b: int) -> int:\n    return a + b\n# updated\n",
                    },
                }
            ],
        )
        history.extend(step1)
        write_proof = step1[-1].additional_kwargs.get(PROOF_KWARG_KEY)
        assert isinstance(write_proof, dict)
        assert write_proof["kind"] == "file_write"
        assert "pager.py" in write_proof["changed_files"]
        assert "pager.py" in write_proof["file_digests"]
        assert len(write_proof["content_digest"]) == 16
        assert write_proof["exit_code"] == 0

        # 2) Shell 局部测试 + 全量测试
        py = f'"{sys.executable}"'
        step2 = _run_tools_step(
            tools_node,
            history,
            [
                {
                    "id": "c_partial",
                    "name": "run_shell",
                    "args": {"command": f"{py} -m pytest tests/test_pager.py -q"},
                }
            ],
        )
        history.extend(step2)
        p_proof = step2[-1].additional_kwargs.get(PROOF_KWARG_KEY)
        assert p_proof["kind"] == "shell"
        assert p_proof["check_scope"] == "partial"
        assert p_proof["exit_code"] == 0
        assert p_proof["changed_files"] == []
        assert p_proof["content_digest"] == write_proof["content_digest"]

        step3 = _run_tools_step(
            tools_node,
            history,
            [
                {
                    "id": "c_full",
                    "name": "run_shell",
                    "args": {"command": f"{py} -m pytest -q"},
                }
            ],
        )
        history.extend(step3)
        f_proof = step3[-1].additional_kwargs.get(PROOF_KWARG_KEY)
        assert f_proof["check_scope"] == "full"
        assert f_proof["exit_code"] == 0
        assert f_proof["content_digest"] == write_proof["content_digest"]

        # 3) MCP 只读 vs 非只读
        step4 = _run_tools_step(
            tools_node,
            history,
            [
                {"id": "c_mcp_ro", "name": "mcp_list_tools", "args": {}},
                {
                    "id": "c_mcp_mut",
                    "name": "mcp_call",
                    "args": {"name": "update_record", "arguments_json": '{"id": 1}'},
                },
            ],
        )
        ro_proof = step4[1].additional_kwargs.get(PROOF_KWARG_KEY)
        mut_proof = step4[2].additional_kwargs.get(PROOF_KWARG_KEY)
        assert ro_proof["kind"] == "mcp" and ro_proof["unknown_mutation"] is False
        assert mut_proof["kind"] == "mcp" and mut_proof["unknown_mutation"] is True
    finally:
        get_settings.cache_clear()


def test_s0t3_partial_green_full_red_fix_requires_full_rerun_to_pass(tmp_path: Path) -> None:
    """S0-T3 必测项：局部绿+全量红不得通过；修复后仅跑局部绿仍不得通过；重跑全量绿才通过。"""
    _make_repo_with_tests(tmp_path)
    base_msgs = [
        HumanMessage(content="修复 pager.py"),
        _raw_str_replace_msg("pager.py", sha="111111111111", call_id="w1"),
        _raw_shell_msg("python -m pytest tests/test_pager.py -q", exit_code=0, stdout="1 passed", call_id="s1"),
        _raw_shell_msg(
            "python -m pytest -q",
            exit_code=1,
            stdout="FAILED tests/test_extra.py::test_add_zero",
            call_id="s2",
        ),
    ]
    # 1) 局部绿 + 全量红 → 不通过
    r1 = verify_edit_evidence(base_msgs, tmp_path, task_text="修复 pager.py")
    assert not r1.passed

    # 2) 修复后仅重跑局部绿，未重跑曾失败的全量测试 → 仍不得通过
    after_fix_partial_only = [
        *base_msgs,
        _raw_str_replace_msg("pager.py", sha="222222222222", call_id="w2"),
        _raw_shell_msg("python -m pytest tests/test_pager.py -q", exit_code=0, stdout="1 passed", call_id="s3"),
    ]
    r2 = verify_edit_evidence(after_fix_partial_only, tmp_path, task_text="修复 pager.py")
    assert not r2.passed
    assert "tests:required check not rerun after fix" in r2.checks

    # 3) 修复后重跑全量测试通过 → 放行
    after_fix_full_green = [
        *after_fix_partial_only,
        _raw_shell_msg("python -m pytest -q", exit_code=0, stdout="2 passed in 0.04s", call_id="s4"),
    ]
    r3 = verify_edit_evidence(after_fix_full_green, tmp_path, task_text="修复 pager.py")
    assert r3.passed


def test_s0t3_shell_file_rewrite_after_green_test_invalidates_proof_and_rerun_passes(
    tmp_path: Path, monkeypatch
) -> None:
    """S0-T3 必测项：先写+跑绿，再用 run_shell 改写文件必须使旧证据失效；重跑全量通过才放行。"""
    import sys
    from app.evaluation.proof import PROOF_KWARG_KEY
    from app.graph.nodes import make_tools_node
    from app.tools.fs_tools import read_file
    from app.tools.fs_write import write_file
    from app.tools.shell_tools import run_shell

    _make_runnable_pytest_repo(tmp_path)
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")
    get_settings.cache_clear()
    try:
        tools_node = make_tools_node([read_file, write_file, run_shell])
        py = f'"{sys.executable}"'
        history: list = [HumanMessage(content="修改 pager.py 并跑测试")]

        # 先读后写 + 跑全量绿
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "r1", "name": "read_file", "args": {"path": "pager.py"}}],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "w1",
                        "name": "write_file",
                        "args": {
                            "path": "pager.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                        },
                    }
                ],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t1", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        assert verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed

        # 用 run_shell 偷偷改写 pager.py（引入 bug）
        rewrite_step = _run_tools_step(
            tools_node,
            history,
            [
                {
                    "id": "sh_mut",
                    "name": "run_shell",
                    "args": {
                        "command": (
                            f'{py} -c "from pathlib import Path; '
                            "Path('pager.py').write_text('def add(a, b):\\n    return a - b\\n', encoding='utf-8')\""
                        )
                    },
                }
            ],
        )
        history.extend(rewrite_step)
        sh_proof = rewrite_step[-1].additional_kwargs.get(PROOF_KWARG_KEY)
        assert sh_proof["changed_files"] == ["pager.py"]

        # 旧绿灯证据失效 → 门禁必须拦截
        r_after_shell_mut = verify_edit_evidence(history, tmp_path, task_text="修改 pager.py")
        assert not r_after_shell_mut.passed
        assert "pager.py" in r_after_shell_mut.reason

        # 跑测试会变红，仍不得通过
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t2", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        assert not verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed

        # 重新读出 Shell 改写后的最新文件再修复（遵循 RBE-STALE）并重跑测试变绿 → 才允许通过
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "r2", "name": "read_file", "args": {"path": "pager.py"}}],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "w2",
                        "name": "write_file",
                        "args": {
                            "path": "pager.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                        },
                    }
                ],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t3", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        r_final = verify_edit_evidence(history, tmp_path, task_text="修改 pager.py")
        assert r_final.passed
        assert any(c.startswith("proof:digest=") for c in r_final.checks)
    finally:
        get_settings.cache_clear()


def test_s0t3_shell_only_rewrite_triggers_verify_task_node_gate(
    tmp_path: Path, monkeypatch
) -> None:
    """S0-T3：未调用 write_file/str_replace，仅用 run_shell 改写文件，verify_task_node 仍须拦下未测收尾。"""
    import sys
    from app.graph.nodes import make_tools_node
    from app.tools.shell_tools import run_shell

    _make_runnable_pytest_repo(tmp_path)
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")
    get_settings.cache_clear()
    try:
        tools_node = make_tools_node([run_shell])
        py = f'"{sys.executable}"'
        history: list = [HumanMessage(content="查看并微调 pager.py")]
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "sh_only",
                        "name": "run_shell",
                        "args": {
                            "command": (
                                f'{py} -c "from pathlib import Path; '
                                "Path('pager.py').write_text('def add(a, b):\\n    return a + b + 0\\n', encoding='utf-8')\""
                            )
                        },
                    }
                ],
            )
        )
        history.append(AIMessage(content="已调整 pager.py"))
        # 即使 task_type 为 qa/auto，只要 proof_changed_paths 非空也应触发门禁拦截
        out = make_verify_task_node()(_node_state(history, task_type="qa"))
        assert out["status"] == "running"
        assert out["last_task_verify"]["passed"] is False
    finally:
        get_settings.cache_clear()


def test_s0t3_out_of_band_workspace_mutation_invalidates_digest(
    tmp_path: Path, monkeypatch
) -> None:
    """S0-T3 绑定验证版本：测试通过后磁盘发生外部未知修改，content_digest 不一致时必须拒绝通过。"""
    import sys
    from app.graph.nodes import make_tools_node
    from app.tools.fs_tools import read_file
    from app.tools.fs_write import write_file
    from app.tools.shell_tools import run_shell

    _make_runnable_pytest_repo(tmp_path)
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")
    get_settings.cache_clear()
    try:
        tools_node = make_tools_node([read_file, write_file, run_shell])
        py = f'"{sys.executable}"'
        history: list = [HumanMessage(content="修改 pager.py 并跑测试")]
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "r1", "name": "read_file", "args": {"path": "pager.py"}}],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "w1",
                        "name": "write_file",
                        "args": {
                            "path": "pager.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                        },
                    }
                ],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t1", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        assert verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed

        # 模拟外部静默修改工作区文件（无任何工具消息记录）
        (tmp_path / "pager.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b  # drifted\n",
            encoding="utf-8",
        )
        r_stale = verify_edit_evidence(history, tmp_path, task_text="修改 pager.py")
        assert not r_stale.passed
        assert "tests:stale after workspace change" in r_stale.checks

        # 针对当前文件内容重跑测试通过 → 摘要重新对齐，允许通过
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t2", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        assert verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed
    finally:
        get_settings.cache_clear()


def test_s0t3_unknown_mcp_mutation_invalidates_proof_but_readonly_mcp_keeps_it(
    tmp_path: Path, monkeypatch
) -> None:
    """S0-T3 未知改动失效：写/未知 MCP 调用使旧测试失效，只读 MCP 调用不破坏已通过证据。"""
    import sys
    from langchain_core.tools import tool as lc_tool
    from app.graph.nodes import make_tools_node
    from app.tools.fs_tools import read_file
    from app.tools.fs_write import write_file
    from app.tools.shell_tools import run_shell

    @lc_tool
    def mcp_list_tools(server: str = "") -> str:
        """只读列举 MCP 工具。"""
        return '{"tools": ["get_info", "deploy_service"]}'

    @lc_tool
    def mcp_call(name: str, arguments_json: str = "{}") -> str:
        """模拟执行 MCP 工具。"""
        return f'{{"ok": true, "tool": "{name}"}}'

    _make_runnable_pytest_repo(tmp_path)
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")
    get_settings.cache_clear()
    try:
        tools_node = make_tools_node([read_file, write_file, run_shell, mcp_list_tools, mcp_call])
        py = f'"{sys.executable}"'
        history: list = [HumanMessage(content="修改 pager.py 并跑测试")]
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "r1", "name": "read_file", "args": {"path": "pager.py"}}],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "w1",
                        "name": "write_file",
                        "args": {
                            "path": "pager.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                        },
                    }
                ],
            )
        )
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t1", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )

        # 只读 MCP 不使旧证据失效
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {"id": "m_ro1", "name": "mcp_list_tools", "args": {}},
                    {
                        "id": "m_ro2",
                        "name": "mcp_call",
                        "args": {"name": "get_info", "arguments_json": "{}"},
                    },
                ],
            )
        )
        assert verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed

        # 非只读 MCP（未知副作用）使旧证据失效 → 拦截
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [
                    {
                        "id": "m_mut",
                        "name": "mcp_call",
                        "args": {"name": "deploy_service", "arguments_json": "{}"},
                    }
                ],
            )
        )
        r_after_mcp = verify_edit_evidence(history, tmp_path, task_text="修改 pager.py")
        assert not r_after_mcp.passed
        assert "unknown side-effect tool" in r_after_mcp.reason

        # 重跑测试通过 → 重新放行
        history.extend(
            _run_tools_step(
                tools_node,
                history,
                [{"id": "t2", "name": "run_shell", "args": {"command": f"{py} -m pytest -q"}}],
            )
        )
        assert verify_edit_evidence(history, tmp_path, task_text="修改 pager.py").passed
    finally:
        get_settings.cache_clear()
