"""MCP-PAR T0：mcp_call_many 分段并发（写作分隔点、读段并发、网关批调用优先、本地线程池兜底）。"""

from __future__ import annotations

import json
import threading
import time

from app.config import Settings
from app.tools.mcp_client import McpToolInfo
from app.tools.mcp_dynamic import GATEWAY_BATCH_TOOL, call_mcp_many, make_mcp_dynamic_tools


class TimedFakeClient:
    """
    假网关：get_* / list_* 只读、delete_* / foo_* 当写；每笔睡 delay 秒并记录起止时间。

    - boom：抛异常；err_tool：返回客户端风格的 isError 文本；
    - with_gateway=True 时名录里带 gateway_call_many，并在「网关内」并发执行整段；
    - gateway_fails=True 时 gateway_call_many 返回错误文本（模拟旧网关 / 整批被拒）。
    """

    def __init__(self, delay: float = 0.3, *, with_gateway: bool = False, gateway_fails: bool = False):
        self.delay = delay
        self.with_gateway = with_gateway
        self.gateway_fails = gateway_fails
        self.lock = threading.Lock()
        self.spans: dict[str, tuple[float, float]] = {}
        self.calls: list[str] = []
        self.gateway_calls = 0
        self.running = 0
        self.max_running = 0

    def list_tools(self):
        names = ["get_a", "get_b", "get_c", "get_d", "delete_x", "foo_tool"]
        if self.with_gateway:
            names.append(GATEWAY_BATCH_TOOL)
        return [McpToolInfo(name=n, description=n, input_schema={"type": "object"}) for n in names]

    def _inner(self, name: str, arguments: dict) -> str:
        tag = arguments.get("tag", name)
        with self.lock:
            self.calls.append(tag)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        start = time.perf_counter()
        try:
            time.sleep(self.delay)
            if name == "boom":
                raise RuntimeError("boom failed")
            if name == "err_tool":
                return f"Error calling tool {name}: bad input"
            return f"ok:{tag}"
        finally:
            with self.lock:
                self.running -= 1
                self.spans[tag] = (start, time.perf_counter())

    def call_tool(self, name: str, arguments: dict | None = None) -> str:
        arguments = dict(arguments or {})
        if name != GATEWAY_BATCH_TOOL:
            return self._inner(name, arguments)
        with self.lock:
            self.gateway_calls += 1
        if self.gateway_fails or not self.with_gateway:
            return f"Error calling tool {name}: 一批最多 32 笔调用"
        items = arguments["calls"]
        out: list[dict | None] = [None] * len(items)

        def _run(k: int, it: dict) -> None:
            try:
                out[k] = {"index": k, "name": it["name"], "ok": True,
                          "result": self._inner(it["name"], it.get("arguments") or {})}
            except Exception as exc:  # noqa: BLE001
                out[k] = {"index": k, "name": it["name"], "ok": False, "error": str(exc)}

        threads = [threading.Thread(target=_run, args=(k, it)) for k, it in enumerate(items)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return json.dumps({"mode": "parallel", "count": len(out), "results": out})


def _readonly(name: str, _args: dict) -> bool:
    """测试用只读判定：get_ 前缀算读。"""
    return name.startswith("get_")


def _c(name: str, tag: str) -> dict:
    return {"name": name, "arguments": {"tag": tag}}


def test_all_reads_run_concurrently_and_keep_order():
    client = TimedFakeClient(0.3)
    calls = [_c("get_a", "a"), _c("get_b", "b"), _c("get_c", "c"), _c("get_d", "d")]
    t0 = time.perf_counter()
    body = call_mcp_many(client, calls, is_readonly=_readonly, max_workers=4)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.6  # 串行要 1.2 s
    assert body["mode"] == "parallel"
    assert body["segments"] == ["R4"]
    assert [r["index"] for r in body["results"]] == [0, 1, 2, 3]
    assert [r["result"] for r in body["results"]] == ["ok:a", "ok:b", "ok:c", "ok:d"]
    assert client.max_running == 4


def test_write_is_a_barrier_between_read_segments():
    client = TimedFakeClient(0.3)
    calls = [_c("get_a", "r1"), _c("get_b", "r2"), _c("delete_x", "w"), _c("get_c", "r3"), _c("get_d", "r4")]
    t0 = time.perf_counter()
    body = call_mcp_many(client, calls, is_readonly=_readonly, max_workers=4)
    elapsed = time.perf_counter() - t0

    assert body["segments"] == ["R2", "W1", "R2"]
    s = client.spans
    # 写开始时前两读都已结束；后两读都在写结束之后才开始
    assert s["w"][0] >= max(s["r1"][1], s["r2"][1])
    assert min(s["r3"][0], s["r4"][0]) >= s["w"][1]
    assert 0.85 <= elapsed < 1.3  # 3 段 × 0.3 s，而不是 5 × 0.3 s
    assert [r["index"] for r in body["results"]] == [0, 1, 2, 3, 4]
    assert all(r["ok"] for r in body["results"])


def test_unknown_tool_is_treated_as_write():
    client = TimedFakeClient(0.01)
    calls = [_c("get_a", "a"), _c("foo_tool", "f"), _c("get_b", "b")]
    body = call_mcp_many(client, calls, is_readonly=_readonly)
    assert body["segments"] == ["R1", "W1", "R1"]
    assert body["mode"] == "serial"
    assert client.calls == ["a", "f", "b"]


def test_failure_is_isolated_to_its_own_item():
    client = TimedFakeClient(0.05)
    calls = [_c("get_a", "a"), {"name": "boom", "arguments": {}}, {"name": "err_tool", "arguments": {}}, _c("get_b", "b")]
    body = call_mcp_many(client, calls, is_readonly=lambda n, a: True, max_workers=4)
    results = body["results"]
    assert [r["ok"] for r in results] == [True, False, False, True]
    assert "boom failed" in results[1]["error"]
    assert results[2]["error"].startswith("Error calling tool err_tool:")


def test_invalid_items_are_rejected_without_calling():
    client = TimedFakeClient(0.01)
    calls = ["oops", {"name": "get_a", "arguments": "bad"}, {"arguments": {}}, {"name": "read_file"}, _c("get_b", "b")]
    body = call_mcp_many(client, calls, is_readonly=_readonly)
    errors = [r.get("error") for r in body["results"]]
    assert errors[:4] == ["missing name", "arguments must be object", "missing name", "reserved local tool name"]
    assert body["results"][4]["ok"] is True
    assert client.calls == ["b"]


def test_read_segments_go_to_gateway_batch_once_each():
    client = TimedFakeClient(0.3, with_gateway=True)
    calls = [_c("get_a", "r1"), _c("get_b", "r2"), _c("delete_x", "w"), _c("get_c", "r3"), _c("get_d", "r4")]
    body = call_mcp_many(client, calls, is_readonly=_readonly, use_gateway=True)

    assert body["mode"] == "gateway_parallel"
    assert client.gateway_calls == 2  # 两个读段各一次网关批调用；写段单独直调
    assert [r["result"] for r in body["results"]] == ["ok:r1", "ok:r2", "ok:w", "ok:r3", "ok:r4"]
    assert client.spans["w"][0] >= max(client.spans["r1"][1], client.spans["r2"][1])


def test_gateway_batch_failure_falls_back_to_local_pool():
    client = TimedFakeClient(0.3, with_gateway=True, gateway_fails=True)
    calls = [_c("get_a", "a"), _c("get_b", "b"), _c("get_c", "c")]
    t0 = time.perf_counter()
    body = call_mcp_many(client, calls, is_readonly=_readonly, use_gateway=True)
    assert time.perf_counter() - t0 < 0.6
    assert client.gateway_calls == 1
    assert body["mode"] == "parallel"
    assert all(r["ok"] for r in body["results"])


def test_tool_uses_gateway_when_catalog_has_batch_tool():
    client = TimedFakeClient(0.05, with_gateway=True)
    tools = {t.name: t for t in make_mcp_dynamic_tools(client, Settings(mcp_par_enabled=True))}
    out = json.loads(tools["mcp_call_many"].invoke(
        {"calls_json": json.dumps([_c("get_a", "a"), _c("get_b", "b")])}
    ))
    assert out["mode"] == "gateway_parallel"
    assert out["segments"] == ["R2"]
    assert client.gateway_calls == 1


def test_tool_runs_serial_when_switch_off():
    client = TimedFakeClient(0.05)
    tools = {t.name: t for t in make_mcp_dynamic_tools(client, Settings(mcp_par_enabled=False))}
    out = json.loads(tools["mcp_call_many"].invoke(
        {"calls_json": json.dumps([_c("get_a", "a"), _c("get_b", "b"), _c("get_c", "c")])}
    ))
    assert out["mode"] == "serial"
    assert out["segments"] == ["W1", "W1", "W1"]
    assert client.max_running == 1
    assert client.calls == ["a", "b", "c"]


def test_tool_classifies_with_hitl_heuristics():
    """真实判定：get_* 像只读并发；delete_* 当写作分隔点。"""
    client = TimedFakeClient(0.01)
    tools = {t.name: t for t in make_mcp_dynamic_tools(client, Settings())}
    out = json.loads(tools["mcp_call_many"].invoke(
        {"calls_json": json.dumps([_c("get_a", "a"), _c("get_b", "b"), _c("delete_x", "w")])}
    ))
    assert out["segments"] == ["R2", "W1"]
    assert out["mode"] == "parallel"
