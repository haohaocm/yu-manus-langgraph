"""
MCP-PAR T1：真网关烟测 —— 同一批调用分别用「串行 / Python 线程池 / 网关批调用」执行，对比耗时与结果。

前提：mcp-java 网关已启动（默认 http://127.0.0.1:8090/mcp）。
脚本自己起一个「每次睡 DELAY 秒」的本地 HTTP 服务，让网关内置 http_get 去请求它，模拟慢的只读工具；
批次中间插一笔 text_transform（看不出只读 → 当写），验证写作分隔点。

用法：
    .venv\\Scripts\\python.exe scripts\\mcp_par_smoke.py [--url http://127.0.0.1:8090/mcp] [--delay 1.0]
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.hitl.policy import looks_readonly_mcp_call  # noqa: E402
from app.tools.mcp_client import McpGatewayClient  # noqa: E402
from app.tools.mcp_dynamic import GATEWAY_BATCH_TOOL, call_mcp_many, make_mcp_dynamic_tools  # noqa: E402


def start_slow_server(delay: float) -> ThreadingHTTPServer:
    """起一个本地 HTTP 服务：每个 GET 睡 delay 秒后返回路径文本；返回已在后台线程运行的服务。"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            """睡 delay 秒后回显请求路径。"""
            time.sleep(delay)
            body = f"slow:{self.path}".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            """静默访问日志。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def build_calls(port: int) -> list[dict]:
    """批次：[读, 读, 当写, 读, 读]，读是 http_get 慢服务，当写的是 text_transform。"""

    def get(tag: str) -> dict:
        return {"name": "http_get", "arguments": {"url": f"http://127.0.0.1:{port}/{tag}"}}

    return [
        get("r1"),
        get("r2"),
        {"name": "text_transform", "arguments": {"text": "hello_world", "op": "upper"}},
        get("r3"),
        get("r4"),
    ]


def comparable(results: list[dict]) -> list:
    """把结果项收成可比较的形式：http_get 只比 status 与 body（costMs 每次不同）。"""
    out = []
    for r in results:
        if not r.get("ok"):
            out.append(("error", r.get("name")))
            continue
        text = r.get("result") or ""
        try:
            obj = json.loads(text)
            out.append((r["name"], obj.get("status"), obj.get("body")))
        except (json.JSONDecodeError, AttributeError):
            out.append((r["name"], text))
    return out


def main() -> int:
    """依次跑三种模式并打印耗时表；三种结果一致且并发明显更快则返回 0。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8090/mcp")
    ap.add_argument("--delay", type=float, default=1.0)
    opts = ap.parse_args()

    settings = Settings(mcp_enabled=True, mcp_gateway_url=opts.url)
    client = McpGatewayClient(settings)
    infos = {t.name: t for t in client.list_tools()}
    has_batch = GATEWAY_BATCH_TOOL in infos
    print(f"网关工具 {len(infos)} 个；gateway_call_many={'有' if has_batch else '无'}")

    def is_readonly(name: str, args: dict) -> bool:
        """与 mcp_call_many 相同的判定：HITL 启发式 + 网关说明书。"""
        info = infos.get(name)
        schema = {"name": info.name, "description": info.description, "input_schema": info.input_schema} if info else None
        return looks_readonly_mcp_call(name, args, schema=schema)

    server = start_slow_server(opts.delay)
    calls = build_calls(server.server_address[1])
    runs: list[tuple[str, dict, float]] = []
    try:
        for label, kwargs in (
            ("串行", {"parallel": False}),
            ("Python 线程池", {"parallel": True, "use_gateway": False}),
            ("网关批调用", {"parallel": True, "use_gateway": has_batch}),
        ):
            t0 = time.perf_counter()
            body = call_mcp_many(client, calls, is_readonly=is_readonly, max_workers=4, **kwargs)
            runs.append((label, body, time.perf_counter() - t0))

        # 再走一次真正的工具入口（模型看到的 mcp_call_many），确认默认就走网关
        tool = {t.name: t for t in make_mcp_dynamic_tools(client, settings)}["mcp_call_many"]
        t0 = time.perf_counter()
        body = json.loads(tool.invoke({"calls_json": json.dumps(calls)}))
        runs.append(("工具入口 mcp_call_many", body, time.perf_counter() - t0))
    finally:
        server.shutdown()

    print(f"\n批次 5 笔（每笔慢服务 {opts.delay:.1f}s）：[http_get, http_get, text_transform, http_get, http_get]")
    print(f"{'方式':<22}{'mode':<18}{'segments':<20}{'耗时(s)':>8}  ok")
    for label, body, cost in runs:
        oks = sum(1 for r in body["results"] if r.get("ok"))
        print(f"{label:<22}{body['mode']:<18}{','.join(body['segments']):<20}{cost:>8.2f}  {oks}/{body['count']}")

    baseline = comparable(runs[0][1]["results"])
    same = all(comparable(b["results"]) == baseline for _, b, _ in runs[1:])
    serial_cost = runs[0][2]
    fastest_par = min(c for _, _, c in runs[1:])
    print(f"\n结果一致：{same}；串行 {serial_cost:.2f}s → 并发最快 {fastest_par:.2f}s")
    print("示例结果项：", json.dumps(runs[-1][1]["results"][2], ensure_ascii=False))
    return 0 if same and fastest_par < serial_cost * 0.75 else 1


if __name__ == "__main__":
    raise SystemExit(main())
