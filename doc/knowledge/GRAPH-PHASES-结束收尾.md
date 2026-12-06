# GRAPH-PHASES：结束收尾（persist_run）本仓库落地

> 状态：**P0～P4 收口**（2026-12-06）  
> 计划：[`../development/plans/2026-12-05-GRAPH-PHASES-结束收尾节点.md`](../development/plans/2026-12-05-GRAPH-PHASES-结束收尾节点.md)  
> 共享落盘：`app/runtime/persist_run.py` · 图节点：`persist_run` · 过程缓冲：`begin_run_event_log` / `mirror_step_logs`

---

## 1. 三阶段心智（本刀只做 post）

| 阶段 | 含义 | 本仓库现状 |
|------|------|------------|
| **INGRESS（图外）** | 开跑门卫 | `prepare_ingress`（≠ 图内预处理） |
| **intake / execute** | 图内整理与干活 | rewrite→clf→plan?→reason⇄tools→verify→summarize；**本刀未拆分子图** |
| **post** | 结束收尾 / 落盘 | **`persist_run` 节点** + 共享 `persist_run_artifacts` |

口诀：**过程里往 state/内存追加；需要归档落盘的，成功路径走 persist_run。**

---

## 2. 成功路径

```text
… → verify_task → summarize → persist_run → END
```

- `persist_run`：**不调模型**；组装 event log、异步写 `artifacts/event_logs`、`task_store.mark_finished`。  
- state：`run_id`（INGRESS 写入）、`persist_run_done=True`（落盘后）。  
- `manus` 成功尾：若已 `persist_run_done`，**不再二次 flush**（仅可拼 API 用快照）。

---

## 3. 取消 / HITL：进不了节点，仍要同一套落盘

| 出口 | 是否经过图内 `persist_run` | 落盘怎么做 |
|------|---------------------------|------------|
| 正常跑完 | ✅ | 节点内 `persist_run_artifacts` |
| **用户 Stop / cancelled** | 常被 stream 打断；若图内已是 cancelled 可直达节点 | `_finish_cancelled_run` / `persist_run` → **同一** `persist_run_artifacts`；ATTEMPT-HIST 另写 `suppressed_run_ids`（见 [ATTEMPT-HIST](ATTEMPT-HIST-本仓库落地.md)） |
| **HITL waiting** | ❌ 在 interrupt 处返回 | 目前多为 `mark_finished(waiting_hitl)`；**完整 event log 拼装未强制**（与 P1 未收编项一致） |
| 异常 error | ❌ | `mark_finished(error)`；完整 log 视路径而定 |

**不要假设：** 点了停止也会走进图里的 `persist_run` 节点。  
**要假设：** 取消的审计落盘与成功共用 `persist_run_artifacts`，避免两套实现。

HITL **批准/拒绝后续跑完**：会再次走到 `summarize → persist_run`；resume 前重置 `persist_run_done=False`，**复用本轮 `run_id`**（不新发号，以免消息打标与会话晋升错位）。

---

## 4. 与「各类历史」的关系（复习）

| 种类 | 过程中 | 结束落盘 |
|------|--------|----------|
| `messages` / checkpoint | 节点级追加并可能中途落库 | **不**改成只在 persist_run 写 |
| `step_logs` | state 变量追加 | 被编进 event log 内容 |
| Event log jsonl | **P4**：开跑 `begin_run_event_log`；stream 中 `mirror_step_logs` / `node` 事件逐步追加 | **persist_run / 取消**：`take_and_finalize` 后 flush（无缓冲则反构兜底） |
| 工具工作区文件 | 工具当时写 | persist_run 不负责重写 |

记忆分层见 [MEM-LAYERS](MEM-LAYERS-三类记忆.md)：结束节点 flush **运行日志**，正常结束 **晋升** `committed_run_ids`；取消见 [ATTEMPT-HIST](ATTEMPT-HIST-本仓库落地.md)。

---

## 5. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_graph_phases_p1_persist.py tests/test_graph_phases_p2_node.py tests/test_graph_phases_p4_event_buffer.py tests/test_stop_run_s1_stream.py -q
```

---

## 6. 未做

完整 intake/execute 子图拆分另开计划。