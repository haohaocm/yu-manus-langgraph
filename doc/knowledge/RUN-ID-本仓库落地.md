# RUN-ID：本仓库落地（运行身份）

> 状态：**R0～R4 收口**（2026-12-05）  
> 计划：[`../development/plans/2026-12-05-RUN-ID-运行身份.md`](../development/plans/2026-12-05-RUN-ID-运行身份.md)  
> 方案：**后端发号**（INGRESS 生成 → SSE `start` 回传 → Stop 带 `run_id` 取消）

---

## 1. 分层

| 层 | 含义 | 本仓库 |
|----|------|--------|
| user | 账号 | 暂无 |
| thread | 会话 | `thread_id` |
| **run** | 一次开跑 / 点发送 | **`run_id`（UUID）** |
| SSE | 本轮事件流连接 | EventSource |

---

## 2. 链路

```text
开跑 → prepare_ingress：uuid + begin_run(tid, rid)
     → SSE start { thread_id, run_id }   ← 进图前尽早回传
     → 消费循环 is_cancelled(..., run_id=rid)
Stop → GET/POST /agent/cancel?run_id=…&thread_id=…
     → 只置该 run 旗标；旧 run 不影响新活跃 run
```

兼容：只传 `thread_id` 时取消该 thread **当前活跃** run。

---

## 3. 关键符号

| 符号 | 作用 |
|------|------|
| `begin_run` / `request_cancel` / `is_cancelled` / `active_run_id` | `app/runtime/cancel_registry.py` |
| `IngressContext.run_id` | 开跑身份 |
| `/agent/cancel` | query：`run_id` 与/或 `thread_id` |
| `/stream` `currentRunId` | 存 start 事件，Stop 带回 |

---

## 4. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_run_id_r1_registry.py tests/test_run_id_r3_api.py tests/test_stop_run_s0_registry.py tests/test_stop_run_s1_stream.py tests/test_stop_run_s2_api.py -q
```

---

## 5. 下一步

- **ATTEMPT-HIST**：取消轮不进表面历史（依赖本身份）  
- 限流等仍属 INGRESS 加厚  
