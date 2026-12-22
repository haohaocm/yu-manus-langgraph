"""GATE-TRIGGER T0：任务类型混合分类（规则先判、低置信问本地小模型）；T1：本轮写过文件即触发门禁。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.config import get_settings
from app.graph.nodes import make_task_clf_node, make_verify_task_node
from app.reason_task.clf import classify_task_type
from app.reason_task.llm_clf import classify_task_type_hybrid, classify_task_type_llm
from app.reason_task.types import TaskType
from evals.eng.runner import _PROMPT_SUFFIX
from tests.test_verify_gate import _env, _node_state, _shell, _tool, _write_ok

_TASKS_DIR = Path(__file__).resolve().parents[1] / "evals" / "eng" / "tasks"
_READONLY_TASKS = {"locate_and_explain"}


class _FakeClf:
    """假分类模型：返回预设文本，记录调用次数；``error`` 非空时抛异常。"""

    def __init__(self, reply: str = "", error: Exception | None = None) -> None:
        """``reply``：模型回复正文；``error``：每次调用抛出的异常。"""
        self.reply = reply
        self.error = error
        self.calls = 0

    def invoke(self, messages: list) -> AIMessage:
        """模拟 ``BaseChatModel.invoke``。"""
        self.calls += 1
        if self.error is not None:
            raise self.error
        return AIMessage(content=self.reply)


def _eval_prompts() -> list[tuple[str, str]]:
    """读取评测题：(题目 id, 带评测后缀的题面)。"""
    out = []
    for path in sorted(_TASKS_DIR.glob("*/task.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out.append((data["id"], data["prompt"] + _PROMPT_SUFFIX))
    return out


# ---------- 规则层 ----------


@pytest.mark.parametrize("task_id,prompt", _eval_prompts())
def test_rules_classify_eval_tasks(task_id: str, prompt: str) -> None:
    """规则模式：11 道改码题判 edit，只读题不判 edit。"""
    kind = classify_task_type(prompt).task_type
    if task_id in _READONLY_TASKS:
        assert kind != TaskType.EDIT
    else:
        assert kind == TaskType.EDIT, task_id


def test_rules_confidence_levels() -> None:
    """强改码词 / 寒暄 / 只读声明为高置信；一般改码动作词与无信号为低置信。"""
    assert classify_task_type("请修复 pager.py 的分页 bug").confidence == "high"
    assert classify_task_type("你好").confidence == "high"
    assert classify_task_type("只读代码回答 RETRY_LIMIT 在哪").confidence == "high"
    assert classify_task_type("给 cleanup.py 增加 --dry-run 参数").confidence == "low"
    assert classify_task_type("看一下这个项目吧").confidence == "low"


def test_readonly_declaration_vs_local_constraint() -> None:
    """「不要修改任何文件」是只读声明；「不要修改方法签名」只是局部约束，仍判 edit。"""
    ro = classify_task_type("RETRY_LIMIT 在哪个文件？请只读代码回答，不要修改任何文件")
    assert ro.task_type in {TaskType.EXPLORE, TaskType.QA}
    stub = classify_task_type("请按 docstring 实现全部方法，不要修改方法签名")
    assert stub.task_type == TaskType.EDIT


def test_explain_with_edit_verb_stays_qa() -> None:
    """讲解句带一般改码动作词：仍判 qa（低置信，交模型复判）。"""
    v = classify_task_type("解释一下新增的这个函数是做什么的")
    assert v.task_type == TaskType.QA and v.confidence == "low"


def test_edit_verb_beats_explore_word() -> None:
    """「增加折扣码……补一段用法说明」：一般改码动作词优先于「用法」，判 edit。"""
    v = classify_task_type("请给订单系统增加折扣码功能，并在 README 里补一段用法说明")
    assert v.task_type == TaskType.EDIT


# ---------- 混合层 ----------


def test_hybrid_high_confidence_skips_model() -> None:
    """规则高置信：直接定案，不建模型也不调模型。"""
    built: list[int] = []

    def factory():
        built.append(1)
        return _FakeClf('{"task_type": "qa"}')

    v = classify_task_type_hybrid("请修复 pager.py 的 bug", model_factory=factory, mode="hybrid")
    assert v.task_type == TaskType.EDIT and v.source == "rules"
    assert built == []


def test_hybrid_low_confidence_uses_model() -> None:
    """规则低置信：调小模型并采用其结论。"""
    fake = _FakeClf('```json\n{"task_type": "edit", "confidence": "high", "reason": "要改代码"}\n```')
    v = classify_task_type_hybrid("看一下 cleanup.py 吧", model_factory=lambda: fake, mode="hybrid")
    assert fake.calls == 1
    assert v.task_type == TaskType.EDIT and v.source == "llm"


def test_llm_garbage_or_error_falls_back_to_rules() -> None:
    """模型输出坏掉 / 报错 / 没有模型：回退规则结论。"""
    text = "给 cleanup.py 增加 --dry-run 参数"
    for model in (_FakeClf("我觉得是改代码"), _FakeClf(error=RuntimeError("boom")), None):
        v = classify_task_type_llm(text, model)
        assert v.source == "rules" and v.task_type == TaskType.EDIT


def test_llm_readonly_low_confidence_guarded_to_general() -> None:
    """模型判只读类但自评低置信：改按 general（不收紧写工具）。"""
    fake = _FakeClf('{"task_type": "explore", "confidence": "low", "reason": "不确定"}')
    v = classify_task_type_llm("看一下 cleanup.py 吧", fake)
    assert v.task_type == TaskType.GENERAL
    assert any(s.startswith("readonly_guard") for s in v.signals)


def test_llm_readonly_vs_strong_edit_guarded() -> None:
    """规则已见强改码词，模型却判 qa：改按 general。"""
    fake = _FakeClf('{"task_type": "qa", "confidence": "high"}')
    v = classify_task_type_llm("解释一下如何修复这个 bug", fake)
    assert v.task_type == TaskType.GENERAL


def test_llm_readonly_high_confidence_kept() -> None:
    """模型高置信判 qa 且规则无强改码词：采用 qa。"""
    fake = _FakeClf('{"task_type": "qa", "confidence": "high"}')
    v = classify_task_type_llm("解释一下新增的这个函数是做什么的", fake)
    assert v.task_type == TaskType.QA


def test_rules_mode_never_calls_model() -> None:
    """rules 模式：即使低置信也不建模型。"""
    built: list[int] = []
    v = classify_task_type_hybrid(
        "看一下这个项目吧", model_factory=lambda: built.append(1), mode="rules"
    )
    assert v.source == "rules" and built == []


def test_factory_error_falls_back() -> None:
    """建模型报错（如本地服务未配置）：回退规则。"""

    def factory():
        raise RuntimeError("no local model")

    v = classify_task_type_hybrid("给 cleanup.py 增加参数", model_factory=factory, mode="hybrid")
    assert v.source == "rules" and v.task_type == TaskType.EDIT


# ---------- 节点接入 ----------


def test_task_clf_node_hybrid_uses_factory(monkeypatch) -> None:
    """节点：hybrid 模式低置信题调工厂模型，结论与置信度写入 state 与日志。"""
    monkeypatch.setenv("TASK_CLF_MODE", "hybrid")
    get_settings.cache_clear()
    fake = _FakeClf('{"task_type": "edit", "confidence": "high", "reason": "改代码"}')
    try:
        out = make_task_clf_node(model_factory=lambda: fake)(
            {"messages": [], "query_rewrite_text": "看一下 cleanup.py 吧", "step_logs": []}
        )
        assert out["task_type"] == "edit" and out["task_type_source"] == "llm"
        assert "conf=high source=llm" in out["step_logs"][-1]
        assert fake.calls == 1
    finally:
        get_settings.cache_clear()


# ---------- T1：门禁兜底触发（本轮成功写过文件即检查） ----------


def _with_tests(tmp_path: Path) -> None:
    """在工作区放一个测试文件，使门禁要求「写入后跑过测试」。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_pager.py").write_text("def test_x():\n    pass\n", encoding="utf-8")


def test_t1_general_with_write_but_no_tests_blocked(tmp_path: Path, monkeypatch) -> None:
    """general 类写了文件、工作区有测试但没跑：被门禁挡回，日志标出写入触发。"""
    _env(monkeypatch, tmp_path)
    _with_tests(tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [HumanMessage(content="改一下 pager"), _write_ok(), AIMessage(content="改好了")],
                task_type="general",
            )
        )
        assert out["status"] == "running"
        assert out["edit_gate_blocks"] == 1
        assert "no test command ran after the last write" in out["messages"][0].content
        assert any("verify_gate : trigger=writes" in line for line in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_t1_general_with_write_and_green_tests_passes(tmp_path: Path, monkeypatch) -> None:
    """general 类写了文件且写入后测试通过：放行。"""
    _env(monkeypatch, tmp_path)
    _with_tests(tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [
                    HumanMessage(content="改一下 pager"),
                    _write_ok(),
                    _shell("ok exit_code=0 command='python -m pytest -q'\n1 passed"),
                ],
                task_type="general",
            )
        )
        assert "status" not in out
        assert out["last_task_verify"]["passed"] is True
    finally:
        get_settings.cache_clear()


def test_t1_general_without_write_not_checked(tmp_path: Path, monkeypatch) -> None:
    """general 类没写文件：门禁不检查，直接放行（不要求写入证据）。"""
    _env(monkeypatch, tmp_path)
    _with_tests(tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [HumanMessage(content="看看这个项目"), AIMessage(content="项目结构如下……")],
                task_type="general",
            )
        )
        assert "status" not in out
        assert "edit_gate_blocks" not in out
        assert not any("verify_gate : trigger=writes" in line for line in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_t1_failed_write_does_not_trigger(tmp_path: Path, monkeypatch) -> None:
    """写工具返回 error（没写成）不算本轮写入：general 类不触发门禁。"""
    _env(monkeypatch, tmp_path)
    _with_tests(tmp_path)
    try:
        failed = _tool("str_replace", "error: old text not found in pager.py", "w1")
        out = make_verify_task_node()(
            _node_state([HumanMessage(content="改一下 pager"), failed], task_type="general")
        )
        assert "status" not in out
        assert "edit_gate_blocks" not in out
    finally:
        get_settings.cache_clear()


def test_t1_previous_turn_write_does_not_trigger(tmp_path: Path, monkeypatch) -> None:
    """上一轮的写入不算本轮：本轮 qa 只问解释，不触发门禁。"""
    _env(monkeypatch, tmp_path)
    _with_tests(tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state(
                [
                    HumanMessage(content="上一轮改 pager"),
                    _write_ok("w-old"),
                    HumanMessage(content="解释一下刚才的改动"),
                    AIMessage(content="刚才改了……"),
                ],
                task_type="qa",
            )
        )
        assert "status" not in out
        assert "edit_gate_blocks" not in out
    finally:
        get_settings.cache_clear()


def test_t1_switch_off_skips_write_trigger(tmp_path: Path, monkeypatch) -> None:
    """门禁开关关闭：即使写过文件也不检查。"""
    _env(monkeypatch, tmp_path, VERIFY_EDIT_GATE_ENABLED="false")
    _with_tests(tmp_path)
    try:
        out = make_verify_task_node()(
            _node_state([HumanMessage(content="改 pager"), _write_ok()], task_type="general")
        )
        assert "status" not in out
        assert "edit_gate_blocks" not in out
    finally:
        get_settings.cache_clear()
