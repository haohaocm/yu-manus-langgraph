"""
FastAPI 入口（端口默认 8200）。

以后 Java 业务侧只需转发到本服务；浏览器主入口 GET / 为对话+IDE 壳；正式接口 POST /agent/run。
"""

from __future__ import annotations

import json
from typing import Any

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.config import get_settings
from app.manus import (
    iter_manus_events,
    iter_manus_hitl_resume,
    read_thread_history,
    read_thread_state,
    run_manus,
)
from app.routing.tiers import parse_difficulty
from app.runtime.cancel_registry import active_run_id, is_cancelled, request_cancel
from app.search.compare_demo import compare_bge_search
from app.search.embed import EmbeddingError, get_embedder
from app.api.ingress_auth import install_ingress_api_key_middleware
from app.api.workspace import router as workspace_router
from app.tasks.store import get_task_store

app = FastAPI(title="yu-manus-langgraph", version=__version__)
install_ingress_api_key_middleware(app)
app.include_router(workspace_router)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
)


class AgentRunRequest(BaseModel):
    message: str = Field(..., min_length=1)
    # CA-4：与 thread_id 同义；续跑请传上次返回的值
    session_id: str | None = None
    thread_id: str | None = Field(
        default=None,
        description="LangGraph checkpoint thread；空则新建；与 session_id 二选一即可",
    )
    max_steps: int | None = Field(default=None, ge=1, le=50)
    # ROUTE-SSE T1：可选任务难度（low/mid/high 或 easy/medium/hard）；空则由程序自动判档
    difficulty: str | None = None


class AgentRunResponse(BaseModel):
    """answer / final_answer：给用户看的总结；step_logs：内部轨迹。"""

    answer: str
    final_answer: str = ""
    status: str
    end_reason: str = ""
    verification: str = "not_required"
    verification_reason: str = ""
    steps: int
    step_logs: list[str]
    session_id: str | None = None
    thread_id: str | None = None
    task_id: str | None = None


class EmbedCompareRequest(BaseModel):
    query: str = Field(..., min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)
    # 本地试玩：填绝对路径或相对项目根的路径；浏览器无法直接「选文件夹」给服务端
    workspace_root: str | None = Field(
        default=None,
        description="要索引的工程根；默认 jieba 演示仓或 .env 的 WORKSPACE_ROOT",
    )
    search_mode: str = Field(default="workspace")
    rebuild: bool = Field(default=False, description="强制重建索引（改文件后勾选）")


_STATIC_DIR = Path(__file__).resolve().parent / "static"


def _checked_difficulty(value: str | None) -> str | None:
    """
    ROUTE-SSE T1：入口校验可选难度参数。

    空值返回 ``None``（交给程序自动判档）；写错直接抛 400，避免跑到一半才报错。
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        parse_difficulty(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return text


def _read_static(*parts: str) -> str:
    """读取 app/static 下静态 HTML（对话壳 / 旧页）。"""
    return (_STATIC_DIR.joinpath(*parts)).read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    """主入口：FE-CHAT-A 对话壳。"""
    return _read_static("chat", "index.html")


@app.get("/chat", response_class=HTMLResponse)
def chat_page() -> str:
    """对话壳别名入口。"""
    return _read_static("chat", "index.html")


@app.get("/stream", response_class=HTMLResponse)
def stream_page() -> str:
    """CA-5：旧 SSE 流式试玩前端（静态拆出后兼容保留）。"""
    return _read_static("stream", "index.html")


@app.get("/legacy-run", response_class=HTMLResponse)
def legacy_run_page() -> str:
    """旧非流式 POST 试跑表单。"""
    return _read_static("legacy_run.html")


@app.get("/agent/stream")
def agent_stream(
    message: str = Query(..., min_length=1),
    max_steps: int | None = Query(default=8, ge=1, le=50),
    thread_id: str | None = Query(default=None),
    difficulty: str | None = Query(default=None, description="可选任务难度 low/mid/high；空则自动判档"),
):
    """
    CA-5 + SSE-TOK + HITL：节点事件 / summarize token；遇审批则 ``hitl_required``。

    浏览器可用 EventSource 订阅；每条 ``data:`` 为一行 JSON。
    ROUTE-SSE T1：可选 ``difficulty`` 透传为显式档位，写错返回 400。
    """
    tier = _checked_difficulty(difficulty)

    def event_gen():
        try:
            for ev in iter_manus_events(
                message.strip(),
                max_steps=max_steps,
                thread_id=thread_id,
                persist_event_log=True,
                difficulty=tier,
            ):
                payload = json.dumps(ev, ensure_ascii=False)
                yield f"data: {payload}\n\n"
        except Exception as exc:  # noqa: BLE001
            err = json.dumps({"type": "error", "error": str(exc)}, ensure_ascii=False)
            yield f"data: {err}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/agent/hitl/resume")
def agent_hitl_resume(
    thread_id: str = Query(..., min_length=1),
    decision: str = Query(..., pattern="^(approve|reject)$"),
    note: str = Query(default=""),
    difficulty: str | None = Query(default=None, description="可选；空则沿用首跑档位"),
):
    """
    CA-6：人对 ``hitl_required`` 点批准/拒绝后，用 SSE 继续推送后续事件。

    EventSource 只能 GET，故用 query 传 decision，而不是 POST body。
    ROUTE-SSE T1：不传 ``difficulty`` 时沿用首跑档位；传了以其为准，写错返回 400。
    """
    tier = _checked_difficulty(difficulty)

    def event_gen():
        try:
            for ev in iter_manus_hitl_resume(
                thread_id.strip(),
                decision=decision,
                note=note or "",
                persist_event_log=True,
                difficulty=tier,
            ):
                payload = json.dumps(ev, ensure_ascii=False)
                yield f"data: {payload}\n\n"
        except Exception as exc:  # noqa: BLE001
            err = json.dumps({"type": "error", "error": str(exc)}, ensure_ascii=False)
            yield f"data: {err}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _agent_cancel_response(
    thread_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """
    请求取消某一轮运行；优先 run_id，否则取消 thread 当前活跃 run。

    幂等：重复调用仍返回 ok；返回体带回实际作用的 run_id（若可解析）。
    """
    tid = (thread_id or "").strip()
    rid = (run_id or "").strip()
    if not tid and not rid:
        return {
            "ok": False,
            "thread_id": "",
            "run_id": "",
            "status": "missing_thread_or_run_id",
            "cancelled": False,
        }
    ok = request_cancel(tid, run_id=rid or None)
    effective = rid or (active_run_id(tid) if tid else "") or ""
    cancelled = (
        is_cancelled(tid, run_id=rid or None) if ok else False
    )
    return {
        "ok": ok,
        "thread_id": tid,
        "run_id": effective,
        "status": "cancel_requested" if ok else "invalid_identity",
        "cancelled": cancelled,
    }


@app.get("/agent/cancel")
def agent_cancel_get(
    thread_id: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """
    STOP-RUN / RUN-ID：按 run_id（推荐）或 thread_id 请求协作取消。

    至少提供其一；试玩页可用 GET。
    """
    return _agent_cancel_response(thread_id, run_id)


@app.post("/agent/cancel")
def agent_cancel_post(
    thread_id: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """STOP-RUN：POST 形式取消（与 GET 语义相同）。"""
    return _agent_cancel_response(thread_id, run_id)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "UP", "app": "yu-manus-langgraph", "version": __version__}


_COMPARE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>bge hybrid search</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem; }
    textarea, input[type=text] { width: 100%; box-sizing: border-box; }
    textarea { min-height: 72px; }
    button { margin-top: 0.75rem; padding: 0.5rem 1rem; }
    pre { background: #f4f4f4; padding: 1rem; overflow: auto; white-space: pre-wrap; }
    .hint { color: #555; font-size: 0.9rem; }
    label { display: block; margin-top: 0.6rem; }
  </style>
</head>
<body>
  <h1>bge hybrid 全仓检索试玩</h1>
  <p class="hint">
    仅 bge（无 stub）。须开隧道 <code>18001→8001</code>。
    在下方填<strong>本机文件夹路径</strong>（资源管理器地址栏复制即可；浏览器无法把「选中的文件夹」直接传给服务器）。
    返回 <a href="/">Agent 试跑</a>。
  </p>
  <form id="f">
    <label>工作区路径 workspace_root<br/>
      <input type="text" name="workspace_root" id="ws"
        value="artifacts/workspace_demos/github_jieba" />
    </label>
    <p class="hint">快捷：jieba 演示仓已预填；也可改成 sample_forge 或其它工程绝对路径。</p>
    <button type="button" id="btn-jieba">填入 jieba</button>
    <button type="button" id="btn-forge">填入 sample_forge</button>
    <label>query<br/><textarea name="query" required>中文分词 精确模式 搜索引擎模式</textarea></label>
    <label>top_k <input name="top_k" type="number" value="5" min="1" max="20" /></label>
    <label>search_mode
      <select name="search_mode">
        <option value="workspace" selected>workspace（全仓）</option>
        <option value="corpus">corpus（仅 SEARCH_CORPUS_DIR）</option>
      </select>
    </label>
    <label><input type="checkbox" name="rebuild" id="rebuild" /> 强制重建索引 rebuild</label>
    <br/>
    <button type="submit">检索打分</button>
  </form>
  <p id="meta" class="hint"></p>
  <pre id="out">等待…</pre>
  <script>
    document.getElementById('btn-jieba').onclick = () => {
      document.getElementById('ws').value = 'artifacts/workspace_demos/github_jieba';
    };
    document.getElementById('btn-forge').onclick = () => {
      document.getElementById('ws').value = 'artifacts/corpus/sample_forge';
    };
    const f = document.getElementById('f');
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      document.getElementById('out').textContent = '运行中（首次全仓 embed 可能较慢）…';
      document.getElementById('meta').textContent = '';
      const fd = new FormData(f);
      const body = {
        query: fd.get('query'),
        top_k: Number(fd.get('top_k') || 5),
        workspace_root: fd.get('workspace_root'),
        search_mode: fd.get('search_mode') || 'workspace',
        rebuild: document.getElementById('rebuild').checked
      };
      try {
        const r = await fetch('/api/embed-compare', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        });
        const data = await r.json();
        if (!data.ok) {
          document.getElementById('out').textContent = data.error || JSON.stringify(data, null, 2);
          return;
        }
        document.getElementById('meta').textContent =
          `workspace=${data.workspace_root} mode=${data.search_mode} chunks=${data.chunk_count} alpha=${data.alpha} backend=${data.bge.backend} dim=${data.bge.dim} rebuild=${data.rebuild}`;
        document.getElementById('out').textContent = (data.bge.hits || []).map(h =>
          `${h.rank}. hybrid=${h.hybrid} bm25=${h.bm25_raw} emb=${h.emb_raw}\\n   ${h.path}\\n   ${h.excerpt}`
        ).join('\\n\\n');
      } catch (err) {
        document.getElementById('out').textContent = String(err);
      }
    });
  </script>
</body>
</html>
"""


@app.get("/embed-compare", response_class=HTMLResponse)
def embed_compare_page() -> str:
    return _COMPARE_HTML


@app.post("/api/embed-compare")
def embed_compare_api(body: EmbedCompareRequest) -> dict[str, Any]:
    return compare_bge_search(
        body.query,
        top_k=body.top_k,
        workspace_root=body.workspace_root,
        search_mode=body.search_mode,
        rebuild=body.rebuild,
    )


@app.get("/api/embed-ping")
def embed_ping() -> dict[str, Any]:
    """探测当前默认 embedder（http 时即 bge）。"""
    try:
        emb = get_embedder()
        if hasattr(emb, "ping"):
            return {"backend": emb.name, **emb.ping()}  # type: ignore[misc]
        vecs = emb.embed(["ping"])
        return {"backend": emb.name, "ok": True, "dim": len(vecs[0]) if vecs else None}
    except EmbeddingError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}



@app.get("/agent/run")
def agent_run_get_help(
    message: str | None = Query(default=None, description="若提供则直接以 GET 试跑（仅便于浏览器调试）"),
    max_steps: int | None = Query(default=None, ge=1, le=50),
    difficulty: str | None = Query(default=None, description="可选任务难度 low/mid/high；空则自动判档"),
):
    """
    浏览器直接打开本路径时是 GET。
    - 不带参数：返回用法说明（不再 405）
    - 带 ?message=...：方便地址栏快速试跑（可选 ``difficulty``，写错返回 400）
    """
    if message and message.strip():
        result = run_manus(
            message.strip(), max_steps=max_steps, difficulty=_checked_difficulty(difficulty)
        )
        tid = result.get("thread_id")
        return AgentRunResponse(
            answer=result["answer"],
            final_answer=result.get("final_answer") or result["answer"],
            status=result["status"],
            end_reason=result.get("end_reason") or "",
            verification=result.get("verification") or "not_required",
            verification_reason=result.get("verification_reason") or "",
            steps=result["steps"],
            step_logs=result["step_logs"],
            session_id=tid,
            thread_id=tid,
            task_id=result.get("task_id") or tid,
        )
    return JSONResponse(
        {
            "ok": True,
            "hint": "浏览器地址栏只能发 GET。正式调用请 POST /agent/run，或打开 / 、/docs 试跑。",
            "try": "http://127.0.0.1:8200/agent/run?message=请调用%20add%20计算%201%2B2%20然后%20terminate",
            "post_example": {
                "url": "/agent/run",
                "method": "POST",
                "body": {
                    "message": "请调用 add 计算 2+3，然后 terminate(outcome=success)",
                    "max_steps": 8,
                },
            },
            "ui": "/",
            "docs": "/docs",
        }
    )


@app.get("/agent/threads/{thread_id}")
def agent_thread_state(thread_id: str, history: bool = Query(default=False)):
    """CA-4：读 SQLite 中该 thread 的当前状态；history=true 时附带 checkpoint 历史。"""
    state = read_thread_state(thread_id)
    if history:
        return {"state": state, "history": read_thread_history(thread_id)}
    return state


@app.get("/agent/tasks")
def agent_list_tasks(limit: int = Query(default=20, ge=1, le=100)):
    """CA-4 S6：最近任务名片列表（不含 checkpoint 正文）。"""
    store = get_task_store()
    return {"tasks": [t.to_dict() for t in store.list_recent(limit=limit)]}


@app.get("/agent/tasks/{task_id}")
def agent_get_task(task_id: str):
    """CA-4 S6：单个任务名片。"""
    store = get_task_store()
    info = store.get(task_id)
    if info is None:
        return JSONResponse({"ok": False, "error": "task not found"}, status_code=404)
    return info.to_dict()


@app.post("/agent/run", response_model=AgentRunResponse)
def agent_run(body: AgentRunRequest) -> AgentRunResponse:
    """Run Manus once (sync)；可带 thread_id/session_id 续跑；可选 ``difficulty``（写错返回 400）。"""
    tid = body.thread_id or body.session_id
    result = run_manus(
        body.message,
        max_steps=body.max_steps,
        thread_id=tid,
        difficulty=_checked_difficulty(body.difficulty),
    )
    out_tid = result.get("thread_id")
    out_task = result.get("task_id") or out_tid
    return AgentRunResponse(
        answer=result["answer"],
        final_answer=result.get("final_answer") or result["answer"],
        status=result["status"],
        end_reason=result.get("end_reason") or "",
        verification=result.get("verification") or "not_required",
        verification_reason=result.get("verification_reason") or "",
        steps=result["steps"],
        step_logs=result["step_logs"],
        session_id=out_tid,
        thread_id=out_tid,
        task_id=out_task,
    )


def create_app() -> FastAPI:
    return app


if __name__ == "__main__":
    import uvicorn

    s = get_settings()
    uvicorn.run("app.main:app", host=s.api_host, port=s.api_port, reload=False)
