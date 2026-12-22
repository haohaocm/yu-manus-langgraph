"""STEP-STOP T1：AI 完成裁判（规则先判、AI 后判）。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.evaluation.completion_judge import (
    build_completion_judge_messages,
    changed_paths,
    parse_completion_judge_output,
    run_completion_judge,
)
from app.graph.nodes import make_verify_task_node
from evals.eng.runner import extract_metrics


class _FakeJudge:
    """假裁判模型：按顺序返回预设文本，记录调用次数与收到的消息。"""

    def __init__(self, *replies: str, error: Exception | None = None) -> None:
        """``replies`` 依次返回；``error`` 非空时每次调用抛出该异常。"""
        self.replies = list(replies)
        self.error = error
        self.calls: list[list] = []

    def invoke(self, messages: list) -> AIMessage:
        """模拟 ``BaseChatModel.invoke``。"""
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        return AIMessage(content=self.replies.pop(0) if self.replies else "")


def _tool(name: str, content: str, call_id: str) -> ToolMessage:
    """构造带工具名的 ToolMessage。"""
    return ToolMessage(content=content, tool_call_id=call_id, name=name)


def _green_turn() -> list:
    """规则层会通过的一轮：有成功写入，写入后 pytest 通过。"""
    return [
        HumanMessage(content="给 pager.py 加 paginate 和 page_count 两个函数并跑 pytest"),
        _tool("write_file", "ok path=pager.py bytes=80", "w1"),
        _tool("run_shell", "ok exit_code=0 command='python -m pytest -q'\n2 passed", "s1"),
    ]


def _env(monkeypatch, tmp_path: Path, **extra: str) -> None:
    """离线环境：工作区指向 tmp_path，旧计划门禁关，AI 裁判按 extra 设置。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("PLAN_VERIFY_TASK_ENABLED", "false")
    monkeypatch.setenv("MCP_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("COMPLETION_JUDGE_ENABLED", "true")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    (tmp_path / "pager.py").write_text("def paginate(items, n):\n    return []\n", encoding="utf-8")


def _state(messages: list, **extra) -> dict:
    """最小 verify_task 节点输入状态。"""
    base = {
        "messages": messages,
        "status": "completed",
        "end_reason": "",
        "step_logs": [],
        "task_type": "edit",
        "query_rewrite_text": "给 pager.py 加 paginate 和 page_count 两个函数并跑 pytest",
        "edit_gate_blocks": 0,
        "completion_judge_blocks": 0,
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
    }
    base.update(extra)
    return base


# ---------- 纯函数 ----------


def test_parse_tolerates_code_fence_and_noise() -> None:
    """```json 代码块 + 前后杂字也能解析出结论。"""
    v = parse_completion_judge_output(
        '好的：\n```json\n{"done": false, "missing": ["缺 page_count"], "reason": "少一个函数"}\n```'
    )
    assert v is not None and v.done is False
    assert v.missing == ("缺 page_count",)
    assert v.source == "llm"


def test_parse_rejects_non_bool_done_and_garbage() -> None:
    """done 不是布尔 / 不是 JSON → None。"""
    assert parse_completion_judge_output('{"done": "yes"}') is None
    assert parse_completion_judge_output("我觉得做完了") is None
    assert parse_completion_judge_output("") is None


def test_changed_paths_only_successful_writes() -> None:
    """只收成功写入的路径，失败写入与读操作不算，去重保序。"""
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"path": "a.py"}, "id": "c1"}]),
        _tool("write_file", "ok bytes=3", "c1"),
        _tool("str_replace", "error: old text not found in b.py", "c2"),
        _tool("read_file", "ok path=c.py", "c3"),
        _tool("str_replace", "ok path=a.py replacements=1", "c4"),
    ]
    assert changed_paths(msgs) == ["a.py"]


def test_prompt_contains_task_file_content_and_shell_tail(tmp_path: Path) -> None:
    """裁判输入含题目原文、改动文件当前内容、最后一次验证输出。"""
    (tmp_path / "pager.py").write_text("def paginate():\n    pass\n", encoding="utf-8")
    msgs = build_completion_judge_messages(
        task_text="加 paginate",
        turn_messages=_green_turn(),
        workspace_root=tmp_path,
    )
    human = msgs[-1].content
    assert "加 paginate" in human
    assert "def paginate():" in human
    assert "2 passed" in human


def test_prompt_truncates_to_budget(tmp_path: Path) -> None:
    """大文件按字符预算截断，避免撑爆本地 8K 窗口。"""
    (tmp_path / "pager.py").write_text("x = 1\n" * 5000, encoding="utf-8")
    msgs = build_completion_judge_messages(
        task_text="t", turn_messages=_green_turn(), workspace_root=tmp_path, max_chars=2000
    )
    assert len(msgs[-1].content) < 3000
    assert "截断" in msgs[-1].content


def test_run_judge_falls_back_on_error_and_garbage(tmp_path: Path) -> None:
    """模型报错 / 输出坏掉 / 没有模型 → fallback 且 done=True（交还规则）。"""
    kw = {"task_text": "t", "turn_messages": _green_turn(), "workspace_root": tmp_path}
    err = run_completion_judge(_FakeJudge(error=RuntimeError("boom")), **kw)
    bad = run_completion_judge(_FakeJudge("not json"), **kw)
    none = run_completion_judge(None, **kw)
    for v in (err, bad, none):
        assert v.source == "fallback" and v.done is True


# ---------- 节点接入：规则先判、AI 后判 ----------


def test_node_blocks_when_judge_finds_missing(tmp_path: Path, monkeypatch) -> None:
    """规则通过但 AI 指出缺项：挡回 reason，计数 +1，回喂缺失清单。"""
    _env(monkeypatch, tmp_path)
    judge = _FakeJudge('{"done": false, "missing": ["没有实现 page_count"], "reason": "少函数"}')
    try:
        out = make_verify_task_node(judge_model_factory=lambda: judge)(_state(_green_turn()))
        assert out["status"] == "running"
        assert out["completion_judge_blocks"] == 1
        text = out["messages"][0].content
        assert text.startswith("[verify_task_failed]")
        assert "completion judge:" in text and "没有实现 page_count" in text
        assert any(line.startswith("completion_judge : done=False") for line in out["step_logs"])
        assert extract_metrics(out["messages"])["completion_judge_blocks"] == 1
    finally:
        get_settings.cache_clear()


def test_node_passes_when_judge_says_done(tmp_path: Path, monkeypatch) -> None:
    """AI 判完成 → 放行 summarize。"""
    _env(monkeypatch, tmp_path)
    judge = _FakeJudge('{"done": true, "missing": [], "reason": "都做了"}')
    try:
        out = make_verify_task_node(judge_model_factory=lambda: judge)(_state(_green_turn()))
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
        assert "completion_judge:llm done" in out["last_task_verify"]["checks"]
        assert len(judge.calls) == 1
    finally:
        get_settings.cache_clear()


def test_node_garbage_output_falls_back_to_rules(tmp_path: Path, monkeypatch) -> None:
    """裁判输出坏掉：按规则结论放行，不卡任务。"""
    _env(monkeypatch, tmp_path)
    try:
        out = make_verify_task_node(judge_model_factory=lambda: _FakeJudge("嗯嗯"))(
            _state(_green_turn())
        )
        assert out["last_task_verify"]["passed"] is True
        assert "completion_judge:fallback done" in out["last_task_verify"]["checks"]
    finally:
        get_settings.cache_clear()


def test_node_rule_failure_skips_ai(tmp_path: Path, monkeypatch) -> None:
    """规则先判：没写入被 edit 门禁挡下时，不调用 AI。"""
    _env(monkeypatch, tmp_path)
    judge = _FakeJudge('{"done": true}')
    try:
        out = make_verify_task_node(judge_model_factory=lambda: judge)(
            _state([HumanMessage(content="修 pager"), AIMessage(content="已修好")])
        )
        assert out["status"] == "running"
        assert "edit gate:" in out["messages"][0].content
        assert judge.calls == []
    finally:
        get_settings.cache_clear()


def test_node_switch_off_never_builds_model(tmp_path: Path, monkeypatch) -> None:
    """开关关闭：不建模型、不调用，行为与旧版一致。"""
    _env(monkeypatch, tmp_path, COMPLETION_JUDGE_ENABLED="false")
    built: list[int] = []

    def factory():
        built.append(1)
        return _FakeJudge('{"done": false, "missing": ["x"]}')

    try:
        out = make_verify_task_node(judge_model_factory=factory)(_state(_green_turn()))
        assert out["last_task_verify"]["passed"] is True
        assert built == []
    finally:
        get_settings.cache_clear()


def test_node_waives_after_max_blocks(tmp_path: Path, monkeypatch) -> None:
    """已挡满上限：不再调 AI，放行并在 end_reason 标注。"""
    _env(monkeypatch, tmp_path, COMPLETION_JUDGE_MAX_BLOCKS="2")
    judge = _FakeJudge('{"done": false, "missing": ["x"]}')
    try:
        out = make_verify_task_node(judge_model_factory=lambda: judge)(
            _state(_green_turn(), completion_judge_blocks=2)
        )
        assert out["last_task_verify"]["passed"] is True
        assert "AI 完成裁判" in out["end_reason"]
        assert judge.calls == []
    finally:
        get_settings.cache_clear()


def test_node_factory_error_falls_back(tmp_path: Path, monkeypatch) -> None:
    """建模型报错（如本地服务未配置）：回退规则放行。"""
    _env(monkeypatch, tmp_path)

    def factory():
        raise RuntimeError("no local model")

    try:
        out = make_verify_task_node(judge_model_factory=factory)(_state(_green_turn()))
        assert out["last_task_verify"]["passed"] is True
        assert "completion_judge:fallback done" in out["last_task_verify"]["checks"]
    finally:
        get_settings.cache_clear()


def test_node_qa_without_writes_skips_ai(tmp_path: Path, monkeypatch) -> None:
    """问答类、本轮无写入：不调 AI。"""
    _env(monkeypatch, tmp_path)
    judge = _FakeJudge('{"done": false, "missing": ["x"]}')
    try:
        out = make_verify_task_node(judge_model_factory=lambda: judge)(
            _state([HumanMessage(content="解释一下"), AIMessage(content="好的")], task_type="qa")
        )
        assert out["last_task_verify"]["passed"] is True
        assert judge.calls == []
    finally:
        get_settings.cache_clear()
