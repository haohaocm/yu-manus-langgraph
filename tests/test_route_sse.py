"""ROUTE-SSE T0～T1：流式入口与 HITL 续跑接多模型路由、HTTP 透传难度（离线，脚本化假模型）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app import main as main_mod
from app.config import get_settings
from app.graph.checkpointing import get_sqlite_checkpointer, reset_checkpointer_singleton_for_tests
from app.manus import (
    _iter_with_route,
    _resolve_resume_route,
    _saved_route_tier,
    iter_manus_events,
    iter_manus_hitl_resume,
)
from app.routing import TierInvoker
from app.routing.context import RouteContext, current_route
from app.tasks.store import reset_task_store_singleton_for_tests
from app.tools.loader import load_agent_tools
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel
from tests.test_routing_graph import _NodeScriptFactory, _settings, _tool_call


def _stream(prompt: str, **kw: Any) -> list[dict]:
    """跑一次流式入口并收集全部事件（关 checkpoint、不落事件日志）。"""
    return list(
        iter_manus_events(
            prompt,
            max_steps=5,
            tools=kw.pop("tools", None) or get_phase1_tools(),
            use_checkpoint=False,
            persist_event_log=False,
            **kw,
        )
    )


def test_stream_mid_reason_deepseek_summarize_local() -> None:
    """显式 mid：reason 走 deepseek、summarize 走 local；start/done 带档位与调用统计。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    events = _stream("请计算 1+2，然后结束", difficulty="mid", route_invoker=inv)
    start, done = events[0], events[-1]
    assert start["type"] == "start" and done["type"] == "done"
    assert done["status"] == "completed"
    assert start["route_tier"] == "mid" and start["route_source"] == "explicit"
    assert done["route_tier"] == "mid"
    built = dict(factory.built)
    assert built["reason"] == "deepseek"
    assert built["summarize"] == "local"
    assert {r["node"] for r in done["call_records"]} >= {"reason", "summarize"}
    assert done["call_stats"]["by_tier"]["mid"]["cost_cny"] > 0


def test_stream_auto_readonly_all_local() -> None:
    """不传 difficulty 但开路由：只读题由 DIFF-CLF 判 low，全程 local、花费 0。"""
    factory = _NodeScriptFactory()
    inv = TierInvoker(_settings(), model_factory=factory)
    events = _stream(
        "请只读代码回答 RETRY_LIMIT 定义在哪个文件，不要修改任何文件",
        route_invoker=inv,
    )
    start, done = events[0], events[-1]
    assert start["route_tier"] == "low" and start["route_source"] == "rules"
    assert any("只读" in r for r in start["route_reason"])
    assert {p for _, p in factory.built} == {"local"}
    assert done["call_stats"]["total"]["cost_cny"] == 0.0


def test_stream_routing_off_single_model() -> None:
    """不开路由、传单一 model：行为同旧版，事件里路由字段为空。"""
    model = ScriptedChatModel(
        responses=[
            _tool_call("terminate", {"reason": "done", "outcome": "success"}, "c1"),
            AIMessage(content="完成。"),
        ]
    )
    events = _stream("直接结束", model=model)
    start, done = events[0], events[-1]
    assert done["status"] == "completed"
    assert start["route_tier"] == "" and done["route_tier"] == ""
    assert done["call_records"] == []


def test_stream_route_visible_inside_tools_and_cleared_after() -> None:
    """图执行期间工具能读到路由上下文（供 Explore 子 agent）；流结束后上下文还原。"""
    seen: list[str] = []

    @tool
    def peek_route() -> str:
        """测试工具：记录当前路由档位。"""
        ctx = current_route()
        seen.append(ctx.task_tier if ctx else "")
        return "ok"

    script = {
        "reason": [
            _tool_call("peek_route", {}, "p1"),
            _tool_call("terminate", {"reason": "done", "outcome": "success"}, "t1"),
        ]
    }

    class _Factory(_NodeScriptFactory):
        """reason 用自定义脚本，其余节点沿用默认脚本。"""

        def __call__(self, profile: str, callbacks: list[Any]) -> ScriptedChatModel:
            node = callbacks[0].node
            if node in script:
                self.built.append((node, profile))
                return ScriptedChatModel(responses=script[node], callbacks=callbacks)
            return super().__call__(profile, callbacks)

    inv = TierInvoker(_settings(), model_factory=_Factory())
    events = _stream(
        "调用 peek_route 然后结束",
        difficulty="high",
        route_invoker=inv,
        tools=[*get_phase1_tools(), peek_route],
    )
    assert events[-1]["status"] == "completed"
    assert seen == ["high"]
    assert current_route() is None


def test_iter_with_route_sets_and_resets_per_step() -> None:
    """包装器：每取一项时路由上下文可见，两次取值之间（交还调用方时）已还原。"""
    ctx = RouteContext(invoker=TierInvoker(_settings(), model_factory=_NodeScriptFactory()), task_tier="mid")

    def gen():
        for _ in range(2):
            yield current_route()

    outside: list[Any] = []
    inside = []
    for item in _iter_with_route(ctx, gen()):
        inside.append(item)
        outside.append(current_route())
    assert inside == [ctx, ctx]
    assert outside == [None, None]


# ---------- T1：HITL 续跑沿用首跑档位 ----------


def _enable_hitl(monkeypatch, tmp_path: Path) -> None:
    """打开 HITL + checkpoint（写文件需审批），工作区落 tmp。"""
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("HITL_TRUST_WORKSPACE_WRITES", "false")
    monkeypatch.setenv("CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("CHECKPOINT_SQLITE_PATH", str(tmp_path / "hitl.sqlite"))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    reset_checkpointer_singleton_for_tests()
    reset_task_store_singleton_for_tests()


class _ReasonScriptFactory(_NodeScriptFactory):
    """reason 节点用给定脚本，其余节点沿用默认脚本。"""

    def __init__(self, reason_script: list[AIMessage]) -> None:
        """``reason_script``：reason 节点依次返回的回复。"""
        super().__init__()
        self.reason_script = reason_script

    def __call__(self, profile: str, callbacks: list[Any]) -> ScriptedChatModel:
        """reason 返回自定义脚本模型，其余交给父类。"""
        if callbacks[0].node == "reason":
            self.built.append(("reason", profile))
            return ScriptedChatModel(responses=list(self.reason_script), callbacks=callbacks)
        return super().__call__(profile, callbacks)


def _interrupt_first_run(tools: list, difficulty: str = "mid") -> str:
    """首跑：按指定档位跑到写文件审批中断，返回 thread_id。"""
    first = _ReasonScriptFactory(
        [_tool_call("write_file", {"path": "outputs/route.txt", "content": "hi"}, "w1")]
    )
    events = list(
        iter_manus_events(
            "写文件然后结束",
            max_steps=8,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
            difficulty=difficulty,
            route_invoker=TierInvoker(_settings(), model_factory=first),
        )
    )
    assert events[-1]["type"] == "hitl_required"
    assert events[0]["route_tier"] == difficulty
    return events[0]["thread_id"]


def _resume_factory() -> _ReasonScriptFactory:
    """续跑用的假工厂：reason 审批后直接 terminate。"""
    return _ReasonScriptFactory(
        [_tool_call("terminate", {"reason": "written", "outcome": "success"}, "t1")]
    )


def test_hitl_resume_reuses_first_run_tier(tmp_path: Path, monkeypatch) -> None:
    """首跑 mid 中断 → 续跑不传 difficulty：沿用 mid，reason 仍走 deepseek。"""
    _enable_hitl(monkeypatch, tmp_path)
    tools = load_agent_tools(include_phase1_helpers=True, persist_long_results=False)
    try:
        tid = _interrupt_first_run(tools, "mid")
        factory = _resume_factory()
        events = list(
            iter_manus_hitl_resume(
                tid,
                decision="approve",
                tools=tools,
                persist_event_log=False,
                route_invoker=TierInvoker(_settings(), model_factory=factory),
            )
        )
        resumed, done = events[0], events[-1]
        assert resumed["type"] == "hitl_resumed"
        assert resumed["route_tier"] == "mid" and resumed["route_source"] == "checkpoint"
        assert done["type"] == "done" and done["status"] == "completed"
        assert done["route_tier"] == "mid"
        assert dict(factory.built)["reason"] == "deepseek"
        assert (tmp_path / "outputs" / "route.txt").read_text(encoding="utf-8") == "hi"
    finally:
        get_settings.cache_clear()
        reset_checkpointer_singleton_for_tests()
        reset_task_store_singleton_for_tests()


def test_hitl_resume_explicit_difficulty_overrides(tmp_path: Path, monkeypatch) -> None:
    """续跑显式传 low：以传入为准，reason 改走 local。"""
    _enable_hitl(monkeypatch, tmp_path)
    tools = load_agent_tools(include_phase1_helpers=True, persist_long_results=False)
    try:
        tid = _interrupt_first_run(tools, "mid")
        factory = _resume_factory()
        events = list(
            iter_manus_hitl_resume(
                tid,
                decision="approve",
                tools=tools,
                persist_event_log=False,
                difficulty="low",
                route_invoker=TierInvoker(_settings(), model_factory=factory),
            )
        )
        assert events[0]["route_tier"] == "low" and events[0]["route_source"] == "explicit"
        assert dict(factory.built)["reason"] == "local"
        assert events[-1]["status"] == "completed"
    finally:
        get_settings.cache_clear()
        reset_checkpointer_singleton_for_tests()
        reset_task_store_singleton_for_tests()


def test_resolve_resume_route_branches() -> None:
    """续跑判定：传 model → 单一；无档位无难度 → 单一；有首跑档位 → checkpoint。"""
    s = _settings(llm_routing_enabled=True)
    assert _resolve_resume_route(s, ScriptedChatModel(responses=[]), "high", "mid", None) is None
    assert _resolve_resume_route(s, None, None, "", None) is None
    ctx = _resolve_resume_route(s, None, None, "high", None)
    assert ctx is not None and ctx.task_tier == "high" and ctx.route_source == "checkpoint"


def test_saved_route_tier_missing_thread_is_empty(tmp_path: Path, monkeypatch) -> None:
    """checkpoint 里没有该 thread：返回空串（按单一模式续跑）。"""
    _enable_hitl(monkeypatch, tmp_path)
    try:
        cp = get_sqlite_checkpointer(get_settings(), path=str(tmp_path / "hitl.sqlite"))
        assert _saved_route_tier(cp, "no-such-thread") == ""
    finally:
        get_settings.cache_clear()
        reset_checkpointer_singleton_for_tests()


# ---------- T1：HTTP 接口透传 difficulty ----------


def _client(monkeypatch) -> TestClient:
    """不启用入口密钥的测试客户端。"""
    monkeypatch.setenv("INGRESS_API_KEY", "")
    get_settings.cache_clear()
    return TestClient(main_mod.app)


def test_api_stream_and_resume_pass_difficulty(monkeypatch) -> None:
    """/agent/stream 与 /agent/hitl/resume 把 difficulty 原样交给流式入口。"""
    seen: dict[str, Any] = {}

    def fake_events(message: str, **kw: Any):
        seen["stream"] = kw.get("difficulty")
        yield {"type": "done"}

    def fake_resume(thread_id: str, **kw: Any):
        seen["resume"] = kw.get("difficulty")
        yield {"type": "done"}

    monkeypatch.setattr(main_mod, "iter_manus_events", fake_events)
    monkeypatch.setattr(main_mod, "iter_manus_hitl_resume", fake_resume)
    client = _client(monkeypatch)
    try:
        assert client.get("/agent/stream", params={"message": "hi", "difficulty": "hard"}).status_code == 200
        assert client.get(
            "/agent/hitl/resume", params={"thread_id": "t", "decision": "approve"}
        ).status_code == 200
        assert seen == {"stream": "hard", "resume": None}
    finally:
        get_settings.cache_clear()


def test_api_run_passes_difficulty(monkeypatch) -> None:
    """POST /agent/run 把 difficulty 交给 run_manus；不传时为 None。"""
    seen: list[Any] = []

    def fake_run(message: str, **kw: Any) -> dict:
        seen.append(kw.get("difficulty"))
        return {"answer": "a", "status": "completed", "steps": 1, "step_logs": [], "thread_id": "t"}

    monkeypatch.setattr(main_mod, "run_manus", fake_run)
    client = _client(monkeypatch)
    try:
        assert client.post("/agent/run", json={"message": "hi", "difficulty": "mid"}).status_code == 200
        assert client.post("/agent/run", json={"message": "hi"}).status_code == 200
        assert seen == ["mid", None]
    finally:
        get_settings.cache_clear()


def test_api_invalid_difficulty_returns_400(monkeypatch) -> None:
    """写错的难度在入口直接 400，不进入 Agent。"""
    called: list[int] = []
    monkeypatch.setattr(main_mod, "iter_manus_events", lambda *a, **k: called.append(1) or iter(()))
    monkeypatch.setattr(main_mod, "run_manus", lambda *a, **k: called.append(1))
    client = _client(monkeypatch)
    try:
        r1 = client.get("/agent/stream", params={"message": "hi", "difficulty": "super-hard"})
        r2 = client.post("/agent/run", json={"message": "hi", "difficulty": "super-hard"})
        r3 = client.get(
            "/agent/hitl/resume",
            params={"thread_id": "t", "decision": "approve", "difficulty": "x"},
        )
        assert (r1.status_code, r2.status_code, r3.status_code) == (400, 400, 400)
        assert "unknown difficulty" in r1.json()["detail"]
        assert called == []
    finally:
        get_settings.cache_clear()
