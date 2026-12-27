"""S0-T4 VERIFY-STATE 明确结束状态验收测试（API、SSE、页面、总结四处一致）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import get_settings
from app.context.memory_layers import SHORT_TERM_KEYS, short_term_reset_values
from app.evaluation.verify_task import VERIFICATION_VALUES, resolve_verification_state
from app.graph.nodes import make_summarize_node, make_verify_task_node
from app.main import app as fastapi_app
from app.manus import _finish_cancelled_run, iter_manus_events, run_manus
from app.tasks.store import SqliteTaskStore


class _CaptureSummaryLLM(BaseChatModel):
    """离线假模型：记录总结节点收到的 prompt，并按设定返回文本。"""

    reply: str = "这是离线模拟总结。"
    seen_prompts: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "capture-summary-fake"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        joined = "\n".join(str(m.content) for m in messages)
        self.seen_prompts.append(joined)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply))])

    def bind_tools(self, tools: Any, **kwargs: Any) -> BaseChatModel:
        return self


class _ScriptedFakeLLM(BaseChatModel):
    """离线假模型：按预置序列依次返回 AIMessage（用于 run_manus / SSE / API 端到端测试）。"""

    script: list[AIMessage]
    idx: int = 0
    seen_prompts: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-verify-state-fake"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_prompts.append("\n".join(str(m.content) for m in messages))
        if self.idx < len(self.script):
            msg = self.script[self.idx]
            self.idx += 1
        else:
            msg = AIMessage(content="默认离线总结答复。")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> BaseChatModel:
        return self


def _env(monkeypatch, workspace: Path) -> None:
    """隔离工作区与门禁配置，关闭 AI 裁判与无关外部依赖。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(workspace))
    monkeypatch.setenv("PLAN_VERIFY_TASK_ENABLED", "true")
    monkeypatch.setenv("VERIFY_EDIT_GATE_ENABLED", "true")
    monkeypatch.setenv("VERIFY_EDIT_GATE_MAX_BLOCKS", "2")
    monkeypatch.setenv("COMPLETION_JUDGE_ENABLED", "false")
    monkeypatch.setenv("PLAN_CLF_ENABLED", "false")
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    monkeypatch.setenv("LONG_MEM_ENABLED", "false")
    monkeypatch.setenv("MODEL_ROUTING_ENABLED", "false")
    get_settings.cache_clear()


def _make_repo_with_tests(root: Path) -> None:
    """创建包含 tests/ 的临时工作区。"""
    (root / "app_mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    tdir = root / "tests"
    tdir.mkdir(exist_ok=True)
    (tdir / "test_app_mod.py").write_text(
        "from app_mod import f\n\ndef test_f():\n    assert f() == 1\n",
        encoding="utf-8",
    )


def _node_state(
    messages: list,
    *,
    task_type: str = "edit",
    status: str = "completed",
    end_reason: str = "done",
    edit_gate_blocks: int = 0,
) -> dict[str, Any]:
    """构造最小 verify_task_node 输入状态。"""
    return {
        "messages": messages,
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "plan_status": [],
        "status": status,
        "end_reason": end_reason,
        "step_logs": [],
        "task_type": task_type,
        "edit_gate_blocks": edit_gate_blocks,
    }


def _tool_msg(name: str, content: str, call_id: str) -> ToolMessage:
    return ToolMessage(content=content, name=name, tool_call_id=call_id)


def test_short_term_memory_resets_verification_fields() -> None:
    """续聊换 run_id 时短期记忆必须重置 verification / verification_reason，避免脏值跨轮。"""
    assert "verification" in SHORT_TERM_KEYS
    assert "verification_reason" in SHORT_TERM_KEYS
    reset = short_term_reset_values(run_id="r1")
    assert reset["verification"] == ""
    assert reset["verification_reason"] == ""


def test_s0t4_waived_after_two_blocks_failed_tests_never_reports_verified(
    tmp_path: Path, monkeypatch
) -> None:
    """连续两次拦截后放行（测试失败）：status=completed 但 verification 必须为 failed，绝不误报 verified。"""
    _make_repo_with_tests(tmp_path)
    _env(monkeypatch, tmp_path)
    try:
        node = make_verify_task_node()
        msgs = [
            HumanMessage(content="修复 app_mod.py 并跑测试"),
            _tool_msg("str_replace", "ok path=app_mod.py replaced=1 sha=111111111111", "w1"),
            _tool_msg(
                "run_shell",
                "ok exit_code=1 timed_out=false cwd=. command='python -m pytest -q'\n"
                "--- stdout ---\nFAILED tests/test_app_mod.py::test_f\n--- stderr ---\n(empty)",
                "s1",
            ),
            AIMessage(content="尝试收尾"),
        ]

        # 第 1 次、第 2 次拦截
        out1 = node(_node_state(msgs, edit_gate_blocks=0))
        assert out1["status"] == "running"
        assert out1["edit_gate_blocks"] == 1
        assert out1["verification"] == "failed"

        out2 = node(_node_state(msgs, edit_gate_blocks=1))
        assert out2["status"] == "running"
        assert out2["edit_gate_blocks"] == 2
        assert out2["verification"] == "failed"

        # 第 3 次达到上限放行：允许进入 summarize，但绝不能标成 verified
        out3 = node(_node_state(msgs, edit_gate_blocks=2))
        assert "status" not in out3  # 放行，保持 completed
        assert out3["verification"] == "failed"
        assert out3["last_task_verify"]["verification"] == "failed"
        assert "VERIFY-GATE 拦截 2 次后放行" in out3["verification_reason"]

        # 总结节点共用同一判定，并把 verification=failed 明确传给总结器
        llm = _CaptureSummaryLLM(reply="", seen_prompts=[])
        sum_state = {
            **_node_state(msgs, edit_gate_blocks=2),
            **out3,
        }
        sum_out = make_summarize_node(llm)(sum_state)
        assert sum_out["verification"] == "failed"
        assert "验证状态：failed" in llm.seen_prompts[-1]
        assert "验证状态：failed" in sum_out["final_answer"]
    finally:
        get_settings.cache_clear()


def test_s0t4_waived_after_two_blocks_missing_tests_reports_unverified(
    tmp_path: Path, monkeypatch
) -> None:
    """连续两次拦截后放行（未跑测试）：verification 必须为 unverified，绝不误报 verified。"""
    _make_repo_with_tests(tmp_path)
    _env(monkeypatch, tmp_path)
    try:
        node = make_verify_task_node()
        msgs = [
            HumanMessage(content="修复 app_mod.py"),
            _tool_msg("write_file", "ok path=app_mod.py bytes=25 sha=222222222222", "w1"),
            AIMessage(content="改完了"),
        ]
        out = node(_node_state(msgs, edit_gate_blocks=2))
        assert "status" not in out
        assert out["verification"] == "unverified"
        assert "VERIFY-GATE 拦截 2 次后放行" in out["verification_reason"]
    finally:
        get_settings.cache_clear()


def test_s0t4_timeout_and_budget_exceeded_preserve_reason_and_unverified() -> None:
    """超时与步数预算耗尽均不得误报已验证，且必须保留原始超时/预算原因。"""
    v_budget = resolve_verification_state(
        status="budget_exceeded",
        end_reason="exceeded max_steps=8 (step=8)",
        task_type="edit",
        last_task_verify={"passed": True, "checks": ["tests:ok after last write"]},
    )
    assert v_budget.verification == "unverified"
    assert "exceeded max_steps=8" in v_budget.reason

    v_timeout = resolve_verification_state(
        status="budget_exceeded",
        end_reason="wall-clock timeout after 120s",
        task_type="edit",
    )
    assert v_timeout.verification == "unverified"
    assert "timeout after 120s" in v_timeout.reason

    # 总结节点在 budget_exceeded 下同样产出 unverified
    llm = _CaptureSummaryLLM(reply="已达步数上限，未完成验证。", seen_prompts=[])
    sum_out = make_summarize_node(llm)(
        {
            "messages": [HumanMessage(content="修改代码并跑测试")],
            "status": "budget_exceeded",
            "end_reason": "wall-clock timeout after 120s",
            "step_logs": ["step1: running"],
            "task_type": "edit",
        }
    )
    assert sum_out["verification"] == "unverified"
    assert "timeout after 120s" in sum_out["verification_reason"]
    assert "验证状态：unverified" in llm.seen_prompts[-1]


def test_s0t4_cancelled_run_preserves_cancel_reason_and_unverified(
    tmp_path: Path, monkeypatch
) -> None:
    """用户取消收尾：status=cancelled，verification=unverified，保留取消原因且不误报已验证。"""
    _env(monkeypatch, tmp_path)
    try:
        store = SqliteTaskStore(tmp_path / "tasks.db")
        store.mark_running("t_cancel", thread_id="t_cancel", title="修改 app_mod.py")
        last_values: dict[str, Any] = {
            "step": 2,
            "step_logs": ["step1: read_file"],
            "messages": [HumanMessage(content="修改 app_mod.py")],
            "plan": [],
            "task_type": "edit",
        }
        done_ev = _finish_cancelled_run(
            tid="t_cancel",
            last_values=last_values,
            user_prompt="修改 app_mod.py",
            persist_event_log=False,
            task_store=store,
            run_id="run_cancel_1",
        )
        assert done_ev["type"] == "done"
        assert done_ev["status"] == "cancelled"
        assert done_ev["verification"] == "unverified"
        assert "user cancelled" in done_ev["verification_reason"]
        assert done_ev["end_reason"] == "user cancelled"
    finally:
        get_settings.cache_clear()


def test_s0t4_repo_without_test_files_never_reports_verified(
    tmp_path: Path, monkeypatch
) -> None:
    """无测试仓库：改代码并手动运行 python -c 通过后允许收尾，但绝不误报 verified（须为 unverified）。"""
    (tmp_path / "util.py").write_text("x = 1\n", encoding="utf-8")
    _env(monkeypatch, tmp_path)
    try:
        node = make_verify_task_node()
        msgs = [
            HumanMessage(content="改 util.py 并验证测试"),
            _tool_msg("write_file", "ok path=util.py bytes=6 sha=aaaaaaaaaaaa", "w1"),
            _tool_msg(
                "run_shell",
                "ok exit_code=0 timed_out=false cwd=. command='python -c \"import util; assert util.x == 1\"'\n"
                "--- stdout ---\n(empty)\n--- stderr ---\n(empty)",
                "s1",
            ),
            AIMessage(content="已手动验证完成"),
        ]
        out = node(_node_state(msgs, task_type="edit"))
        assert "status" not in out  # 允许收尾，不卡死
        assert out["last_task_verify"]["passed"] is True
        assert out["verification"] == "unverified"
        assert "无测试文件" in out["verification_reason"]

        # 题面未提测试、仓库也无测试文件：同样为 unverified，不误报 verified
        msgs_no_hint = [
            HumanMessage(content="把 util.py 的 x 改成 2"),
            _tool_msg("write_file", "ok path=util.py bytes=6 sha=bbbbbbbbbbbb", "w2"),
            AIMessage(content="已改好"),
        ]
        out_no_hint = node(_node_state(msgs_no_hint, task_type="edit"))
        assert "status" not in out_no_hint
        assert out_no_hint["verification"] == "unverified"
    finally:
        get_settings.cache_clear()


def test_s0t4_verified_when_automated_tests_pass_with_digest(
    tmp_path: Path, monkeypatch
) -> None:
    """真改代码且自动化测试通过（无放行/无跳过）：四处统一输出 verified 并携带摘要说明。"""
    _make_repo_with_tests(tmp_path)
    _env(monkeypatch, tmp_path)
    try:
        node = make_verify_task_node()
        msgs = [
            HumanMessage(content="修改 app_mod.py 并跑测试"),
            _tool_msg("str_replace", "ok path=app_mod.py replaced=1 sha=111111111111", "w1"),
            _tool_msg(
                "run_shell",
                "ok exit_code=0 timed_out=false cwd=. command='python -m pytest -q'\n"
                "--- stdout ---\n1 passed in 0.02s\n--- stderr ---\n(empty)",
                "s1",
            ),
            AIMessage(content="已修复并测试通过"),
        ]
        out = node(_node_state(msgs, task_type="edit"))
        assert "status" not in out
        assert out["verification"] == "verified"
        assert "自动化测试验证" in out["verification_reason"]

        llm = _CaptureSummaryLLM(reply="已修改 app_mod.py 并通过 pytest。", seen_prompts=[])
        sum_out = make_summarize_node(llm)({**_node_state(msgs), **out})
        assert sum_out["verification"] == "verified"
        assert "验证状态：verified" in llm.seen_prompts[-1]
    finally:
        get_settings.cache_clear()


def test_s0t4_pure_qa_consistent_across_api_sse_summary_and_ui_assets(
    tmp_path: Path, monkeypatch
) -> None:
    """纯问答不要求写文件，且 API、SSE、总结与前端页面四处展示一致（not_required）。"""
    _make_repo_with_tests(tmp_path)
    _env(monkeypatch, tmp_path)
    ckpt = str(tmp_path / "ckpt.sqlite")
    try:
        # 1) 总结 + 同步 run_manus
        llm_sync = _ScriptedFakeLLM(
            script=[
                AIMessage(content="Python 中列表推导式是一种简洁构造列表的语法。"),
                AIMessage(content="列表推导式用于按规则快速生成新列表。"),
            ],
            seen_prompts=[],
        )
        sync_res = run_manus(
            "解释一下 Python 列表推导式是什么",
            max_steps=4,
            model=llm_sync,
            tools=[],
            persist_event_log=False,
            checkpoint_path=ckpt,
        )
        assert sync_res["status"] == "completed"
        assert sync_res["verification"] == "not_required"
        assert sync_res["verification_reason"]
        assert any("验证状态：not_required" in p for p in llm_sync.seen_prompts)

        # 2) 流式 SSE（iter_manus_events）done 事件与同步结果一致
        llm_sse = _ScriptedFakeLLM(
            script=[
                AIMessage(content="Python 中列表推导式是一种简洁构造列表的语法。"),
                AIMessage(content="列表推导式用于按规则快速生成新列表。"),
            ],
            seen_prompts=[],
        )
        events = list(
            iter_manus_events(
                "解释一下 Python 列表推导式是什么",
                max_steps=4,
                model=llm_sse,
                tools=[],
                persist_event_log=False,
                checkpoint_path=ckpt,
            )
        )
        done_events = [ev for ev in events if ev.get("type") == "done"]
        assert len(done_events) == 1
        assert done_events[0]["status"] == sync_res["status"]
        assert done_events[0]["verification"] == sync_res["verification"] == "not_required"
        assert done_events[0]["verification_reason"] == sync_res["verification_reason"]

        # 3) HTTP API（POST /agent/run）透传同一判定
        monkeypatch.setattr("app.main.run_manus", lambda *a, **kw: sync_res)
        client = TestClient(fastapi_app)
        resp = client.post("/agent/run", json={"message": "解释一下 Python 列表推导式是什么"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["verification"] == "not_required"
        assert body["verification_reason"] == sync_res["verification_reason"]

        # 4) 前端页面资产包含完整 4 态映射且不把 unverified/failed 误标为纯绿完成
        static_root = Path(__file__).resolve().parent.parent / "app" / "static"
        chat_js = (static_root / "chat" / "chat.js").read_text(encoding="utf-8")
        stream_html = (static_root / "stream" / "index.html").read_text(encoding="utf-8")
        for code in VERIFICATION_VALUES:
            assert code in chat_js, f"chat.js 缺少验证状态映射: {code}"
            assert code in stream_html, f"stream/index.html 缺少验证状态映射: {code}"
        assert "verification_reason" in chat_js
        assert "verification_reason" in stream_html
        assert "已完成 · 未验证" in chat_js
        assert "已完成 · 验证失败" in chat_js
        assert "已完成 · 无需验证" in chat_js
        assert "已完成 · 已验证" in chat_js
    finally:
        get_settings.cache_clear()
