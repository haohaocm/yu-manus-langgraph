"""CE-4：MCP 名录静态 + schema/调用按需；含批调用 mcp_call_many（MCP-PAR 分段并发）。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Protocol

from langchain_core.tools import StructuredTool

from app.hitl.policy import looks_readonly_mcp_call
from app.tools.mcp_client import McpToolInfo

# 网关批调用元工具（mcp-java MCP-PAR J0）：一次请求带一段调用，网关内虚拟线程并发
GATEWAY_BATCH_TOOL = "gateway_call_many"
_GATEWAY_META_PREFIX = "gateway_"

_RESERVED = frozenset(
    {
        "terminate",
        "doTerminate",
        "list_dir",
        "read_file",
        "grep",
        "semantic_search",
        "explore_codebase",
    }
)


class SupportsMcpGateway(Protocol):
    def list_tools(self) -> list[McpToolInfo]: ...

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> str: ...


def _validate_call(i: int, item: Any) -> tuple[tuple[int, str, dict[str, Any]] | None, dict[str, Any] | None]:
    """
    校验一项调用。合格返回 ``((index, name, args), None)``，不合格返回 ``(None, 失败结果项)``。

    规则与原串行版一致：arguments 须为对象（缺省视为 {}）、name 必填、不得是本地保留工具名。
    """
    item = item if isinstance(item, dict) else {}
    name = str(item.get("name") or "")
    args = item.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, {"index": i, "name": name, "ok": False, "error": "arguments must be object"}
    if not name:
        return None, {"index": i, "name": name, "ok": False, "error": "missing name"}
    if name in _RESERVED:
        return None, {"index": i, "name": name, "ok": False, "error": "reserved local tool name"}
    return (i, name, args), None


def _call_one(client: SupportsMcpGateway, i: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """
    执行单笔调用并转成结果项；异常只落在本项（ok=false），不外抛。

    客户端对网关 isError 的结果返回 ``Error calling tool <name>: ...`` 文本，这里同样记为 ok=false，
    与网关批调用（gateway_call_many）的口径一致。
    """
    try:
        text = client.call_tool(name, args)
    except Exception as exc:  # noqa: BLE001
        return {"index": i, "name": name, "ok": False, "error": str(exc)}
    if isinstance(text, str) and text.startswith(f"Error calling tool {name}:"):
        return {"index": i, "name": name, "ok": False, "error": text}
    return {"index": i, "name": name, "ok": True, "result": text}


def _segment_calls(
    valid: list[tuple[int, str, dict[str, Any]]],
    is_readonly: Callable[[str, dict[str, Any]], bool],
) -> list[tuple[str, list[tuple[int, str, dict[str, Any]]]]]:
    """
    按原顺序分段：连续的只读调用归入同一「读段」(R)，每笔可能修改的调用单独成「写段」(W)。

    例：[读A, 读B, 写C, 读D, 读E] → [R:[A,B], W:[C], R:[D,E]]。段与段严格按顺序执行，
    所以写之前的读都已完成、写之后的读都在写完成后才开始；判断不了是否只读的一律当写。
    """
    segments: list[tuple[str, list[tuple[int, str, dict[str, Any]]]]] = []
    for call in valid:
        kind = "R" if is_readonly(call[1], call[2]) else "W"
        if kind == "R" and segments and segments[-1][0] == "R":
            segments[-1][1].append(call)
        else:
            segments.append((kind, [call]))
    return segments


def _run_via_gateway(
    client: SupportsMcpGateway,
    seg: list[tuple[int, str, dict[str, Any]]],
) -> list[dict[str, Any]] | None:
    """
    把一个读段整段交给网关 ``gateway_call_many``（网关内并发）；结果按原下标映射回来。

    网关不可用、整批被拒（如超过网关单批上限）或返回格式不对时返回 None，由调用方改走本地线程池。
    """
    payload = {"calls": [{"name": n, "arguments": a} for _, n, a in seg], "parallel": True}
    try:
        text = client.call_tool(GATEWAY_BATCH_TOOL, payload)
        body = json.loads(text)
        items = body["results"]
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(items, list) or len(items) != len(seg):
        return None
    results: list[dict[str, Any]] = []
    for (i, name, _), item in zip(seg, items):
        if not isinstance(item, dict):
            return None
        if item.get("ok"):
            results.append({"index": i, "name": name, "ok": True, "result": item.get("result")})
        else:
            results.append({"index": i, "name": name, "ok": False, "error": item.get("error")})
    return results


def _run_read_segment(
    client: SupportsMcpGateway,
    seg: list[tuple[int, str, dict[str, Any]]],
    *,
    use_gateway: bool,
    max_workers: int,
) -> tuple[list[dict[str, Any]], str]:
    """
    执行一个读段，返回 ``(结果项列表, 本段方式)``；方式为 serial / gateway_parallel / parallel。

    - 只有 1 笔：直接调用；
    - 网关有 gateway_call_many 且段内没有网关元工具：整段交给网关，失败再兜底；
    - 否则：本地线程池并发（每笔各开会话，McpGatewayClient 每次调用独立 asyncio.run，线程安全）。
    """
    if len(seg) == 1:
        i, name, args = seg[0]
        return [_call_one(client, i, name, args)], "serial"
    if use_gateway and not any(n.startswith(_GATEWAY_META_PREFIX) for _, n, _ in seg):
        via = _run_via_gateway(client, seg)
        if via is not None:
            return via, "gateway_parallel"
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(seg)))) as pool:
        futures = [pool.submit(_call_one, client, i, name, args) for i, name, args in seg]
        return [f.result() for f in futures], "parallel"


def call_mcp_many(
    client: SupportsMcpGateway,
    calls: list[Any],
    *,
    is_readonly: Callable[[str, dict[str, Any]], bool] | None = None,
    parallel: bool = True,
    use_gateway: bool = False,
    max_workers: int = 4,
) -> dict[str, Any]:
    """
    批量执行 MCP 调用（MCP-PAR T0）：校验 → 按读写分段 → 段间严格按序、读段内并发。

    参数：
        is_readonly: 判断单笔是否只读；None 时全部当写（等价串行）
        parallel: False 时整批按原顺序串行（开关 MCP_PAR_ENABLED=false）
        use_gateway: 网关是否提供 gateway_call_many；是则读段优先交给网关并发
        max_workers: 本地线程池并发上限
    返回：
        ``{"mode", "count", "segments", "results"}``；results 按传入顺序，单笔失败只记在自己那项。
        mode：有网关并发段为 gateway_parallel，否则有本地并发段为 parallel，否则 serial；
        segments 形如 ``["R2", "W1", "R2"]``，便于排查分段。
    """
    results: list[dict[str, Any] | None] = [None] * len(calls)
    valid: list[tuple[int, str, dict[str, Any]]] = []
    for i, item in enumerate(calls):
        call, error = _validate_call(i, item)
        if call is None:
            results[i] = error
        else:
            valid.append(call)

    readonly = is_readonly if (parallel and is_readonly is not None) else (lambda _n, _a: False)
    segments = _segment_calls(valid, readonly)
    modes: set[str] = set()
    for kind, seg in segments:
        if kind == "R":
            seg_results, how = _run_read_segment(
                client, seg, use_gateway=use_gateway, max_workers=max_workers
            )
            modes.add(how)
        else:
            i, name, args = seg[0]
            seg_results = [_call_one(client, i, name, args)]
        for r in seg_results:
            results[r["index"]] = r

    if "gateway_parallel" in modes:
        mode = "gateway_parallel"
    elif "parallel" in modes:
        mode = "parallel"
    else:
        mode = "serial"
    return {
        "mode": mode,
        "count": len(results),
        "segments": [f"{kind}{len(seg)}" for kind, seg in segments],
        "results": results,
    }


def call_mcp_many_serial(
    client: SupportsMcpGateway,
    calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """逐笔串行执行多笔 MCP 调用（兼容旧接口）；等价于 ``call_mcp_many(parallel=False)`` 的 results。"""
    return call_mcp_many(client, calls, parallel=False)["results"]


def make_mcp_dynamic_tools(client: SupportsMcpGateway, settings: Any = None) -> list[StructuredTool]:
    """
    元工具：
    - mcp_list_tools / mcp_tool_schema / mcp_call
    - mcp_call_many：传入 JSON 列表，连续只读调用并发、可能修改的调用作分隔点按序执行（MCP-PAR）

    settings 可选：读取 ``mcp_par_enabled`` / ``mcp_par_max_workers``，缺省为开启 / 4。
    """
    par_enabled = bool(getattr(settings, "mcp_par_enabled", True))
    par_workers = int(getattr(settings, "mcp_par_max_workers", 4) or 4)
    cache: dict[str, McpToolInfo] = {}

    def _is_readonly(name: str, args: dict[str, Any]) -> bool:
        """按 HITL 同一套启发式判断单笔是否只读；有网关说明书时一并参考。"""
        info = cache.get(name)
        schema = (
            {"name": info.name, "description": info.description, "input_schema": info.input_schema}
            if info
            else None
        )
        return looks_readonly_mcp_call(name, args, schema=schema)

    def _refresh() -> dict[str, McpToolInfo]:
        cache.clear()
        for info in client.list_tools():
            if info.name in _RESERVED:
                continue
            cache[info.name] = info
        return cache

    def mcp_list_tools() -> str:
        """List MCP gateway tools: names and short descriptions only (no parameter schemas)."""
        infos = _refresh()
        if not infos:
            return "MCP catalog: (empty)"
        lines = [f"- {name}: {info.description}" for name, info in sorted(infos.items())]
        return "MCP catalog (names only; use mcp_tool_schema before mcp_call):\n" + "\n".join(lines)

    def mcp_tool_schema(name: str) -> str:
        """Load full JSON parameter schema for one MCP tool. Call this before mcp_call if needed."""
        if not cache:
            _refresh()
        if name not in cache:
            _refresh()
        if name not in cache:
            return f"error: unknown MCP tool: {name}"
        info = cache[name]
        payload = {
            "name": info.name,
            "description": info.description,
            "input_schema": info.input_schema,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def mcp_call(name: str, arguments_json: str = "{}") -> str:
        """Call an MCP gateway tool. arguments_json must be a JSON object matching mcp_tool_schema."""
        try:
            args = json.loads(arguments_json or "{}")
        except json.JSONDecodeError as exc:
            return f"error: invalid arguments_json: {exc}"
        if not isinstance(args, dict):
            return "error: arguments_json must be a JSON object"
        if name in _RESERVED:
            return f"error: reserved local tool name: {name}"
        if not cache:
            _refresh()
        return client.call_tool(name, args)

    def mcp_call_many(calls_json: str) -> str:
        """Call multiple MCP tools from a JSON list. Consecutive read-only calls run concurrently;
        any call that may modify state is a barrier and runs alone in its original position.
        Results keep input order; one failure does not affect the others.

        calls_json example:
        [{"name":"add","arguments":{"a":1,"b":2}},{"name":"echo","arguments":{"text":"hi"}}]
        """
        try:
            calls = json.loads(calls_json or "[]")
        except json.JSONDecodeError as exc:
            return f"error: invalid calls_json: {exc}"
        if not isinstance(calls, list):
            return "error: calls_json must be a JSON array"
        if not cache:
            _refresh()
        body = call_mcp_many(
            client,
            calls,
            is_readonly=_is_readonly,
            parallel=par_enabled,
            use_gateway=GATEWAY_BATCH_TOOL in cache,
            max_workers=par_workers,
        )
        return json.dumps(body, ensure_ascii=False, indent=2)

    return [
        StructuredTool.from_function(
            func=mcp_list_tools,
            name="mcp_list_tools",
            description=mcp_list_tools.__doc__ or "List MCP tools",
        ),
        StructuredTool.from_function(
            func=mcp_tool_schema,
            name="mcp_tool_schema",
            description=mcp_tool_schema.__doc__ or "Get MCP tool schema",
        ),
        StructuredTool.from_function(
            func=mcp_call,
            name="mcp_call",
            description=mcp_call.__doc__ or "Call MCP tool",
        ),
        StructuredTool.from_function(
            func=mcp_call_many,
            name="mcp_call_many",
            description=mcp_call_many.__doc__ or "Call many MCP tools (read-only ones concurrently)",
        ),
    ]
