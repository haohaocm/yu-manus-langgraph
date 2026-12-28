"""
LG-4 系统性验证脚本：环境探针 + 离线 pytest + 终态语义场景 + 本机 API 冒烟。

用法（项目根目录）:
  .\\.venv\\Scripts\\python.exe scripts\\run_verification.py

产出:
  doc/records/artifacts/verification-latest.json
  控制台摘要；exit 0 表示离线层全部通过（live 失败只记 SKIP/FAIL 不拖垮主结论，除非 --strict-live）
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_DIR = ROOT / "doc" / "records" / "artifacts"
ARTIFACT_JSON = ARTIFACT_DIR / "verification-latest.json"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
if not PYTHON.exists():
    PYTHON = Path(sys.executable)


def _http_get(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return True, f"HTTP {resp.status}: {body[:300]}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _http_post_json(url: str, payload: dict, timeout: float = 120.0) -> tuple[bool, str, dict | None]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return True, f"HTTP {resp.status}", json.loads(raw)
            except json.JSONDecodeError:
                return True, f"HTTP {resp.status} non-json: {raw[:300]}", None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return False, f"HTTP {exc.code}: {body[:500]}", None
    except Exception as exc:  # noqa: BLE001
        return False, str(exc), None


def probe_env() -> dict[str, Any]:
    targets = {
        "api_8200": "http://127.0.0.1:8200/health",
        "qwen_18000": "http://127.0.0.1:18000/v1/models",
        "mcp_8090": "http://127.0.0.1:8090/ping",
    }
    out: dict[str, Any] = {}
    for name, url in targets.items():
        ok, detail = _http_get(url)
        out[name] = {"ok": ok, "url": url, "detail": detail}
    return out


def ensure_api() -> dict[str, Any]:
    ok, detail = _http_get("http://127.0.0.1:8200/health")
    if ok:
        return {"action": "reuse", "ok": True, "detail": detail}

    # 尝试后台启动
    log_path = ARTIFACT_DIR / "api-startup.log"
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            [str(PYTHON), "-m", "app.main"],
            cwd=str(ROOT),
            stdout=logf,
            stderr=subprocess.STDOUT,
        )
    for _ in range(20):
        time.sleep(0.5)
        ok, detail = _http_get("http://127.0.0.1:8200/health")
        if ok:
            return {
                "action": "started",
                "ok": True,
                "pid": proc.pid,
                "detail": detail,
                "log": str(log_path),
            }
    return {
        "action": "started",
        "ok": False,
        "pid": proc.pid,
        "detail": detail,
        "log": str(log_path),
    }


def run_pytest_offline() -> dict[str, Any]:
    cmd = [
        str(PYTHON),
        "-m",
        "pytest",
        "-q",
        "tests/test_ending.py",
        "tests/test_phase0_scaffold.py",
        "tests/test_phase1_manus_graph.py",
        "tests/test_phase2_mcp_loader.py",
        "tests/test_phase3_api.py",
        # CE-6 search / semantic_search / prompt routing
        "tests/test_search_chunking.py",
        "tests/test_search_bm25.py",
        "tests/test_search_embedding.py",
        "tests/test_search_hybrid.py",
        "tests/test_search_tool.py",
        "tests/test_ce6_prompt_graph.py",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "cmd": cmd,
        "stdout": (proc.stdout or "")[-2000:],
        "stderr": (proc.stderr or "")[-1000:],
    }


def run_semantic_scenarios() -> dict[str, Any]:
    """假模型覆盖三种终态 + summarize。"""
    sys.path.insert(0, str(ROOT))
    from langchain_core.messages import AIMessage

    from app.manus import run_manus
    from app.tools.local_tools import get_phase1_tools
    from tests.test_phase1_manus_graph import ScriptedChatModel

    tools = get_phase1_tools()
    cases: list[dict[str, Any]] = []

    # completed
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="add",
                tool_calls=[
                    {
                        "name": "add",
                        "args": {"a": 2, "b": 3},
                        "id": "a1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "sum ok"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="2 加 3 等于 5。"),
        ]
    )
    out = run_manus("计算 2+3", model=model, max_steps=5, tools=tools)
    cases.append(
        {
            "name": "completed_add_terminate",
            "ok": out["status"] == "completed"
            and "5" in out["answer"]
            and out.get("end_reason") == "sum ok"
            and any("summarize" in x for x in out["step_logs"]),
            "status": out["status"],
            "end_reason": out.get("end_reason"),
            "answer_preview": (out.get("answer") or "")[:120],
        }
    )

    # abandoned
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="give up",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "abandon", "reason": "缺少搜索工具"},
                        "id": "t2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="抱歉，当前缺少搜索工具，无法完成。"),
        ]
    )
    out = run_manus("搜索今日新闻", model=model, max_steps=3, tools=tools)
    cases.append(
        {
            "name": "abandoned_terminate",
            "ok": out["status"] == "abandoned" and bool(out.get("answer")),
            "status": out["status"],
            "end_reason": out.get("end_reason"),
            "answer_preview": (out.get("answer") or "")[:120],
        }
    )

    # budget_exceeded
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="loop1",
                tool_calls=[
                    {"name": "echo", "args": {"text": "a"}, "id": "e1", "type": "tool_call"}
                ],
            ),
            AIMessage(
                content="loop2",
                tool_calls=[
                    {"name": "echo", "args": {"text": "b"}, "id": "e2", "type": "tool_call"}
                ],
            ),
            AIMessage(content="已达到步数上限，任务未完成。"),
        ]
    )
    out = run_manus("空转", model=model, max_steps=2, tools=tools)
    cases.append(
        {
            "name": "budget_exceeded",
            "ok": out["status"] == "budget_exceeded" and bool(out.get("answer")),
            "status": out["status"],
            "end_reason": out.get("end_reason"),
            "answer_preview": (out.get("answer") or "")[:120],
        }
    )

    # S4-T6（LG-4c）：纯文本无工具 completed 场景与逐节点编排轨迹
    lg4c = run_lg4c_plain_text_scenario()
    cases.append(
        {
            "name": "lg4c_plain_text_completed",
            "ok": lg4c["ok"],
            "status": lg4c["status"],
            "tool_event_count": lg4c["tool_event_count"],
            "checkpoint_count": len(lg4c["checkpoints"]),
            "answer_preview": (lg4c.get("answer") or "")[:120],
        }
    )

    return {"ok": all(c["ok"] for c in cases), "cases": cases, "lg4c_walkthrough": lg4c}


def run_lg4c_plain_text_scenario(
    checkpoint_path: Path | str | None = None,
) -> dict[str, Any]:
    """
    S4-T6（LG-4c）：纯文本 completed 教学场景。

    构造无工具调用的直接回答，验证：
    1. 终态为 ``completed`` 且工具节点/工具事件数为 0；
    2. 逐 checkpoint 标注消息角色、状态合并规则（``add_messages`` vs 覆盖键）、
       路由边与 checkpoint 快照序号，便于对照理解 LangGraph 编排。
    """
    sys.path.insert(0, str(ROOT))
    from langchain_core.messages import AIMessage

    from app.config import get_settings
    from app.graph.checkpointing import reset_checkpointer_singleton_for_tests
    from app.manus import read_thread_history, run_manus
    from app.tools.local_tools import get_phase1_tools
    from tests.test_phase1_manus_graph import ScriptedChatModel

    tools = get_phase1_tools()
    s = get_settings()
    responses: list[AIMessage] = []
    if bool(getattr(s, "query_rewrite_enabled", True)):
        responses.append(
            AIMessage(
                content='{"rewritten_query":"用一句话解释什么是幂等性","need_clarify":false,"confidence":"high"}'
            )
        )
    # reason（无 tool_call 纯文本）-> summarize
    responses.extend(
        [
            AIMessage(content="幂等性是指同一请求执行一次与执行多次产生的系统状态结果相同。"),
            AIMessage(content="幂等性：同一请求重复执行多次，最终系统状态保持一致。"),
        ]
    )
    model = ScriptedChatModel(responses=responses)

    tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    if checkpoint_path is None:
        tmp_dir_obj = tempfile.TemporaryDirectory(prefix="lg4c_")
        ckpt = Path(tmp_dir_obj.name) / "lg4c.sqlite"
    else:
        ckpt = Path(checkpoint_path).resolve()

    reset_checkpointer_singleton_for_tests()
    try:
        out = run_manus(
            "用一句话解释什么是幂等性",
            model=model,
            max_steps=4,
            tools=tools,
            use_checkpoint=True,
            checkpoint_path=str(ckpt),
        )
        tid = str(out.get("thread_id") or "")
        history = read_thread_history(tid, checkpoint_path=str(ckpt)) if tid else []

        # 统计工具事件（排除 tools=[] / tool_calls=0，并核验 checkpoint 中无 ToolMessage）
        step_logs = list(out.get("step_logs") or [])
        tool_events = [
            x
            for x in step_logs
            if (
                "tool_result" in str(x).lower()
                or (
                    "tools=" in str(x).lower()
                    and "tools=[]" not in str(x).lower()
                    and "tool_calls=0" not in str(x).lower()
                )
            )
        ]
        # 逐 checkpoint 倒序（按时间从早到晚）标注角色、状态合并与路由边
        annotated: list[dict[str, Any]] = []
        ordered_hist = list(reversed(history))
        tool_msg_count = 0
        for idx, snap in enumerate(ordered_hist):
            vals = snap.get("values") or {}
            roles = list(snap.get("message_roles") or [])
            if not roles and isinstance(vals.get("messages"), list):
                roles = [type(m).__name__ for m in vals["messages"]]
            tool_msg_count += sum(1 for r in roles if "ToolMessage" in str(r))
            nxt = list(snap.get("next") or [])
            annotated.append(
                {
                    "step_index": idx,
                    "checkpoint_id": snap.get("checkpoint_id"),
                    "next_nodes": nxt,
                    "routing_edge": " -> ".join(nxt) if nxt else "END",
                    "message_roles": roles,
                    "message_count": snap.get("message_count", len(roles)),
                    "status": vals.get("status") or snap.get("status"),
                    "state_merge_note": (
                        "messages 经 add_messages 追加合并；status/step_count/verification 按键覆盖更新"
                    ),
                }
            )

        total_tool_events = len(tool_events) + tool_msg_count
        ver_state = out.get("verification") or out.get("verification_state")
        ok = (
            out.get("status") == "completed"
            and total_tool_events == 0
            and bool(out.get("answer"))
            and "幂等性" in str(out.get("answer"))
            and len(annotated) >= 1
        )
        return {
            "ok": ok,
            "thread_id": tid,
            "status": out.get("status"),
            "verification_state": ver_state,
            "answer": out.get("answer"),
            "tool_event_count": total_tool_events,
            "step_logs": step_logs,
            "checkpoints": annotated,
        }
    finally:
        reset_checkpointer_singleton_for_tests()
        if tmp_dir_obj is not None:
            tmp_dir_obj.cleanup()


def run_lg4b_live_probe(
    *,
    enabled: bool = False,
    model_url: str = "http://127.0.0.1:18000/v1/models",
    api_url: str = "http://127.0.0.1:8200/agent/run",
) -> dict[str, Any]:
    """
    S4-T6（LG-4b）：显式启用的真模型调用与节点输入/输出轨迹解释。

    未显式开启或真模型服务不可达时，明确单列 ``verification_state="unverified"``，绝不假绿。
    """
    if not enabled:
        return {
            "enabled": False,
            "attempted": False,
            "ok": False,
            "verification_state": "unverified",
            "reason": "未显式启用 --live-lg4b（离线默认不发起真模型调用）",
            "node_explanations": [],
        }

    m_ok, m_detail = _http_get(model_url, timeout=3.0)
    if not m_ok:
        return {
            "enabled": True,
            "attempted": False,
            "ok": False,
            "verification_state": "unverified",
            "reason": f"真模型端点不可达（{model_url}: {m_detail}），本项单列为未验证（unverified）",
            "node_explanations": [],
        }

    pok, pdetail, body = _http_post_json(
        api_url,
        {"message": "用一句话解释什么是幂等性，不要调用工具。", "max_steps": 4},
        timeout=120.0,
    )
    if not pok or not isinstance(body, dict):
        return {
            "enabled": True,
            "attempted": True,
            "ok": False,
            "verification_state": "unverified",
            "reason": f"真模型调用未返回有效响应：{pdetail}",
            "node_explanations": [],
        }

    node_explanations = [
        {"node": "reason", "io_note": "输入 HumanMessage 与系统提示，输出纯文本 AIMessage（无 tool_calls）"},
        {"node": "summarize", "io_note": "将最终回答收束为答复正文，写入 answer 与 status"},
        {"node": "persist_run", "io_note": "落盘 checkpoint 与任务摘要"},
    ]
    return {
        "enabled": True,
        "attempted": True,
        "ok": body.get("status") == "completed" and bool(body.get("answer")),
        "verification_state": "verified" if body.get("status") == "completed" else "failed",
        "status": body.get("status"),
        "thread_id": body.get("thread_id"),
        "answer_preview": str(body.get("answer") or "")[:200],
        "node_explanations": node_explanations,
    }


def run_api_smoke(env: dict[str, Any]) -> dict[str, Any]:
    api = env.get("api_8200") or {}
    if not api.get("ok"):
        return {"ok": False, "skipped": False, "detail": "API not up"}

    ok, detail = _http_get("http://127.0.0.1:8200/health")
    health = {"ok": ok, "detail": detail}

    live = {"attempted": False, "ok": False, "detail": "", "body": None}
    if (env.get("qwen_18000") or {}).get("ok"):
        live["attempted"] = True
        pok, pdetail, body = _http_post_json(
            "http://127.0.0.1:8200/agent/run",
            {
                "message": "请调用 add 计算 1+1，然后 terminate，outcome=success，reason=done",
                "max_steps": 6,
            },
            timeout=180,
        )
        live["ok"] = bool(
            pok
            and body
            and body.get("answer")
            and body.get("status")
            in {"completed", "abandoned", "budget_exceeded", "finished", "error"}
        )
        live["detail"] = pdetail
        if body:
            live["body"] = {
                "status": body.get("status"),
                "end_reason": body.get("end_reason"),
                "answer_preview": str(body.get("answer") or "")[:200],
                "steps": body.get("steps"),
            }
    else:
        live["detail"] = "SKIP: Qwen tunnel :18000 down"

    return {"ok": health["ok"], "health": health, "live_agent_run": live}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LG-4 分层验证与编排学习脚本")
    parser.add_argument(
        "--live-lg4b",
        action="store_true",
        help="显式启用 LG-4b 真模型调用与节点轨迹解释（缺模型时单列 unverified）",
    )
    args = parser.parse_args(argv)

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    report: dict[str, Any] = {
        "title": "LG-4 verification",
        "started_at": started,
        "project": str(ROOT),
    }

    report["ensure_api"] = ensure_api()
    report["env"] = probe_env()
    report["pytest_offline"] = run_pytest_offline()
    report["semantic_scenarios"] = run_semantic_scenarios()
    report["lg4b_live"] = run_lg4b_live_probe(enabled=bool(args.live_lg4b))
    report["api_smoke"] = run_api_smoke(report["env"])

    offline_ok = bool(report["pytest_offline"]["ok"] and report["semantic_scenarios"]["ok"])
    api_ok = bool(report["api_smoke"]["ok"])
    live = report["api_smoke"]["live_agent_run"]
    live_ok = (not live.get("attempted")) or bool(live.get("ok"))

    report["summary"] = {
        "offline_ok": offline_ok,
        "api_health_ok": api_ok,
        "live_ok_or_skipped": live_ok,
        "overall_pass_for_lg4": offline_ok and api_ok,
        "notes": [],
    }
    if not (report["env"].get("qwen_18000") or {}).get("ok"):
        report["summary"]["notes"].append("本机 Qwen 隧道 :18000 不可用，真模型 POST 已跳过")
    if not (report["env"].get("mcp_8090") or {}).get("ok"):
        report["summary"]["notes"].append("MCP :8090/ping 不可用（离线语义测试不依赖 MCP）")

    report["finished_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    ARTIFACT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"artifact: {ARTIFACT_JSON}")
    return 0 if report["summary"]["overall_pass_for_lg4"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
