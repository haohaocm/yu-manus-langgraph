# INT-1：Java 网关 ↔ yu-manus-langgraph 契约

> 配套计划：[`../development/plans/2026-12-15-INT-1-Java转发网关对接.md`](../development/plans/2026-12-15-INT-1-Java转发网关对接.md)  
> **状态：** V0～V3 已落地；2026-12-17 联调通过（含 SSE 500 修复与停上游 502）

---

## 1. 角色

| 组件 | 角色 |
|------|------|
| **Java Manus Gateway**（`yu-ai-agent` 内模块） | 网关式代理：路由 / 入站鉴权 / SSE 透传 / `thread_id` 贯穿 |
| **yu-manus-langgraph**（默认 `http://127.0.0.1:8200`） | Agent 上游；图与工具在此执行 |
| **mcp-gateway** | **另一条**链路（工具 MCP），勿与 INT-1 对话代理混淆 |

---

## 2. 上游 HTTP 契约（勿改语义，网关只转发）

| 能力 | 方法 | 路径 | 要点 |
|------|------|------|------|
| 探活 | GET | `/health` | `{ status, app, version }`；**不受** ingress 密钥约束 |
| 同步跑 | POST | `/agent/run` | body：`message`, `thread_id?`, `session_id?`, `max_steps?` |
| 同步说明 | GET | `/agent/run` | 无参返回用法；可带 `?message=` 试跑 |
| SSE 流 | GET | `/agent/stream` | query：`message`, `thread_id?`, `max_steps?`；`text/event-stream` |
| HITL 续 | GET | `/agent/hitl/resume` | query：`thread_id`, `decision=approve\|reject`, `note?` |
| 取消 | GET/POST | `/agent/cancel` | query：`thread_id?`, `run_id?`（至少其一） |
| 读状态 | GET | `/agent/threads/{thread_id}` | checkpoint 当前态 |
| 任务名片 | GET | `/agent/tasks`、`/agent/tasks/{task_id}` | 列表/单条 |

### 2.1 同步响应字段（`POST /agent/run`）

| 字段 | 含义 |
|------|------|
| `answer` / `final_answer` | 给用户看的总结 |
| `status` / `end_reason` | 结束态 |
| `steps` / `step_logs` | 步数与内部轨迹 |
| `thread_id` / `session_id` | 会话键（续聊带回）；二者同义 |
| `task_id` | 任务名片 id（常与 thread 同或关联） |

### 2.2 身份字段

| 字段 | 含义 |
|------|------|
| **`thread_id`** | 多轮 checkpoint 会话键；续聊必带 |
| **`run_id`** | 单次运行 id；**取消**优先用它 |
| **`session_id`** | 与 `thread_id` 同义别名（入参二选一） |

### 2.3 SSE

- 每条：`data: {json}\n\n`
- 常见 `type`：节点事件、token、`hitl_required`、`error`、结束类事件
- 网关：**透传**，不改写业务语义；禁缓冲头：`Cache-Control: no-cache`、`X-Accel-Buffering: no`

---

## 3. 出站鉴权（V0：Python 侧）

环境变量 / Settings：`INGRESS_API_KEY`（`ingress_api_key`）。

| 配置 | 行为 |
|------|------|
| **空**（默认） | 不校验；本地试玩与现有单测不变 |
| **非空** | 仅 **`/agent/*`** 要求密钥；`/health`、页面、`/docs`、`/static` 等不拦 |

请求头（二选一）：

- `X-Manus-Key: <key>`
- `Authorization: Bearer <key>`

失败：`401`，JSON 大致 `{ "ok": false, "error": "unauthorized", "hint": "..." }`。

Java 网关（V1+）出站调用上游时应带同一密钥。

---

## 4. Java 网关对外口（V1 同步 + V2 SSE）

配置：`yu.manus.langgraph.*`（`yu-ai-agent` 的 `application.yml`）。context-path=`/api`。

| Java | 上游 |
|------|------|
| `GET /api/manus/health` | `GET /health` |
| `POST /api/manus/run` | `POST /agent/run`（body：`message`/`threadId`/`sessionId`/`maxSteps` → snake_case） |
| `GET\|POST /api/manus/cancel?threadId=&runId=` | `GET /agent/cancel?thread_id=&run_id=` |
| `GET /api/manus/stream?message=&threadId=&maxSteps=` | `GET /agent/stream`（**SSE 原样透传**） |
| `GET /api/manus/hitl/resume?threadId=&decision=&note=` | `GET /agent/hitl/resume`（**SSE 原样透传**） |

出站密钥：`yu.manus.langgraph.api-key` 或环境变量 `MANUS_INGRESS_API_KEY` → 头 `X-Manus-Key`。  
关闭转发：`yu.manus.langgraph.enabled=false` → **503**，`error=manus gateway disabled`。  
SSE 响应头：`Content-Type: text/event-stream`、`Cache-Control: no-cache`、`X-Accel-Buffering: no`；`sse-timeout-seconds: 0` 表示不设整段读超时。控制器方法须返回 `StreamingResponseBody`（不要用 `ResponseEntity<?>` 混装 JSON），否则 Spring 会把流式 lambda 当普通 body 序列化失败，对外 500。

---

## 5. 错误码约定（V3）

网关自身参数错 → **400**（`message required` 等）。  
上游问题 → 下列机器码写在 JSON 字段 **`error`**：

| HTTP | `error` | 含义 |
|------|---------|------|
| **502** | `upstream_unreachable` | 连不上 Agent（未启动、拒连、网络） |
| **504** | `upstream_timeout` | 连接/读超时 |
| **401/403/404** 等 | `upstream_http` | 上游返回了该状态；另有 `upstreamStatus` |
| **503** | （文案）`manus gateway disabled` | 本网关开关关闭，不是上游挂了 |

示例（上游未开）：

```json
{ "ok": false, "error": "upstream_unreachable", "detail": "上游不可达: ..." }
```

单测：`yu-ai-agent` 的 `ManusUpstreamErrorTest`（指向空端口断言 502）。

---

## 6. 联调清单

### 6.1 正常路径

1. 启动 Python Manus（默认 `127.0.0.1:8200`）；可选双方同一密钥  
2. 启动 Java（`8123`，路径前缀 `/api`）；确认 `yu.manus.langgraph.base-url`  
3. `GET http://127.0.0.1:8123/api/manus/health` → `status=UP`  
4. `POST /api/manus/run` body `{"message":"..."}` → 响应含 `thread_id`；再带该 id 续聊  
5. SSE：`curl -N "http://127.0.0.1:8123/api/manus/stream?message=你好"` 见 `data:` 行  

### 6.2 故障路径（V3 必验）

1. **停掉** Python（或改错 `base-url`）  
2. 再调 `GET /api/manus/health` 或 `POST /api/manus/run`  
3. 期望：**502** + `error=upstream_unreachable`（勿与 503 网关关闭混淆）  

### 6.3 不做（后置）

重试风暴、熔断器全家桶、OAuth 用户体系。

---

## 7. 版本记录

| 日期 | 说明 |
|------|------|
| 2026-12-15 | V0：契约文 + `INGRESS_API_KEY` |
| 2026-12-15 | V1：Java 同步 `/api/manus/{health,run,cancel}` |
| 2026-12-15 | V2：SSE `/stream`、`/hitl/resume` 透传 |
| 2026-12-17 | SSE 500 修复：返回类型改为 `StreamingResponseBody` |
| 2026-12-17 | 联调收口：ApiFox SSE 见 `data:`；停 Python 后 health 为 502 `upstream_unreachable` |
| 2026-12-15 | V3：502/504/`upstream_*` 错误码 + 联调清单收口 |
