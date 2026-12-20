# INGRESS-PRE：本仓库落地（图外开跑管道）

> 状态：**I0～I3 收口**（2026-12-04）  
> 计划：[`../development/plans/2026-12-04-INGRESS-PRE-入图前预处理.md`](../development/plans/2026-12-04-INGRESS-PRE-入图前预处理.md)  
> 关联取消：[`../development/plans/2026-12-04-STOP-RUN-运行取消.md`](../development/plans/2026-12-04-STOP-RUN-运行取消.md)

---

## 1. 解决什么

把 **进图之前** 的开跑准备收成统一函数，避免在 `manus` 里散落 `clear_cancel`、拼初始 state 等。

**是：** 校验 / 规范化 / 清取消旗标 / 拼 `invoke_input`（门卫）。  
**不是：** `query_rewrite` / `plan_clf` / `plan`（仍在图内；日后条理化见待办 **GRAPH-PHASES**）。

```text
HTTP / run_manus / iter_manus_events
  → prepare_ingress(...)          ← 图外 INGRESS
  → graph.stream / invoke
       → query_rewrite → task_clf → plan_clf → …
```

---

## 2. 主 API

| 符号 | 作用 |
|------|------|
| `prepare_ingress(message, *, thread_id, max_steps, resume, settings)` | 开跑门卫 → `IngressContext` |
| `prepare_hitl_resume(thread_id, run_id=…)` | HITL 继续跑：**复用本轮 `run_id`**（与用户句打标一致），清取消旗标；无 id 才兜底新发 |
| `IngressContext` | `thread_id`、`run_id`、`message`、`max_steps`、`invoke_input`、`cancel_cleared`… |

路径：`app/runtime/ingress.py`（与 `cancel_registry` 同包）。

### HITL vs Stop（易混）

| | `prepare_hitl_resume` | STOP-RUN `/agent/cancel` |
|--|----------------------|---------------------------|
| 场景 | 图在 **HITL 打断** 等用户点批准/拒绝后 **继续同一条任务** | 用户 **急停** 整次运行 → `cancelled` |
| 不是 | 不是「进程崩溃恢复」 | 不是 HITL 许可闸 |

---

## 3. 本次完备度（MVP）

已做：规范化、tid/`run_id`、`begin_run`、新跑/续聊 `invoke_input`、挂到 `run_manus` / `iter_manus_events`。  
按 `run_id` 精确取消已在 **[RUN-ID 落地](RUN-ID-本仓库落地.md)** 收口。

**后续可增强（未做）：** 限流/鉴权、服务端多段输入、更严校验短电路。

---

## 4. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_ingress_i1.py tests/test_stop_run_s0_registry.py -q
```

---

## 5. 与其它模块

| 模块 | 关系 |
|------|------|
| STOP-RUN | 开跑时 ingress 清旗标；取消 API 仍按 `thread_id` 置位 |
| QUERY-REWRITE / PLAN-CLF | 图内；勿塞进 ingress |
| GRAPH-PHASES | 日后图内分预处理/执行/后处理子图 |
| FE-STITCH | 半截组句在前端，不在 ingress |
