# GRAPH-PHASES（收窄）：结束收尾节点 `finalize`

> 日安排 T3：[`2026-12-05-今日工作安排.md`](2026-12-05-今日工作安排.md)  
> 用户范围：**不改**预处理（intake）与工作模块（execute）；**先做**结束侧统一落盘/归档。  
> 关联：RUN-ID 已收口；ATTEMPT-HIST 已 ⏸ 延后（本计划不依赖）。  
> 产品对齐：执行中思考/轨迹可先在内存（或 state 变量）累积；**需要落盘的审计类材料**在结束节点统一 flush。

---

## 1. 背景与目标

### 要解决什么

当前「一轮结束该落盘的事」分散在：

- `manus` 尾部：`schedule_flush_events`、`task_store.mark_finished`
- 取消路径：`_finish_cancelled_run`（图外）
- （可选）投影 dump 在 `reason` 内偶发落盘

希望有一个**条理清晰的收尾点**：成功路径走图内 `finalize`；取消/异常尽量调**同一套落盘函数**。

### 目标（白话）

- 执行中：思考、步骤、消息继续在 **内存 / 图 state 变量**里追加（实时可见、可投影）。  
- 任务结束后：把**约定要落盘**的内容（至少 **event log**；任务终态；可选归档清单）在 **`finalize` 统一落盘**。  
- **不动** `query_rewrite` / `plan_clf` / `plan` / `reason` / `tools` 的业务结构。

### 非目标

- 不做完整 intake/execute 子图拆分（仅文档里点名「三阶段」心智）。  
- 不把 checkpoint `messages` 改成「整轮只在结束写盘」（见 §2 约束）。  
- 不做 ATTEMPT-HIST 表面过滤、不做新长期记忆向量库。  
- 不改 HITL 许可语义。

---

## 2. 对「内存实时写 → 结束统一落盘」的结论（H0 产品约束）

| 类别 | 是否「只在结束落盘」 | 说明 |
|------|----------------------|------|
| **Event log（审计 jsonl）** | ✅ **是（本计划主战场）** | 已是内存组装 → 结束 flush；收进 `finalize` / 共享 `persist_run_artifacts` |
| **task_store 终态** | ✅ **是** | `mark_finished` 收到同一收尾函数 |
| **step_logs / 思考轨迹（state 内）** | ⚠️ **过程写变量；随 checkpoint 可能中途已落库** | 执行中写 state 正确；**不要求**也不禁止 checkpointer 中途持久化 |
| **messages（对话/工具）** | ❌ **不能改成仅结束写盘** | LangGraph + HITL + 崩溃恢复依赖**节点级 checkpoint**；大厂也是过程 append |
| **近窗投影** | ❌ **仍每次 reason 现算** | 不是结束节点职责 |
| **工具产生的工作区文件** | ❌ **工具当时写** | 结束节点可「登记路径」，不重做 IO |

**一句话：**  
你的想法对 **审计/归档类落盘** 完全正确、也优秀；对 **会话 checkpoint** 保持边跑边存。结束节点 = **统一 flush 策略**，不是唯一写盘入口。

大厂对照：过程 event/message append（内存或流式库）+ attempt end 时 **finalize / derive / 落审计文件** —— 与本收窄一致。

---

## 3. 现状

| 点 | 现状 |
|----|------|
| 图尾 | `verify_task → summarize → END`（`app/graph/build.py`） |
| 事件落盘 | `build_event_log_from_result` + `schedule_flush_events` 在 **manus** 成功/取消尾部 |
| 任务名片 | `task_store.mark_finished` 同在 manus |
| 取消 | 常 **到不了** summarize；`_finish_cancelled_run` 图外收尾 |
| 阶段文档 | 待办有 GRAPH-PHASES 概念；图上尚未命名 post |

---

## 4. 步骤表

### P0 — 范围钉死（文档，短）

| 项 | 内容 |
|----|------|
| **做什么** | 本文即范围：只加 finalize / 共享落盘；不拆 intake/execute。 |
| **工作目标** | **能力：** 读者分清「过程变量」vs「结束落盘」。 **概念：** post ≠ INGRESS。 **边界：** 见 §1 非目标。 |
| **如何测试** | 计划审阅；你确认后开 P1。 |

### P1 — 抽出共享落盘函数（尚不改图）✅

| 项 | 内容 |
|----|------|
| **做什么** | 新增 `app/runtime/persist_run.py`：`persist_run_artifacts(...)`。内部：组装 EventLog（优先 ingress `run_id`）、flush、`mark_finished`。`run_manus` / `iter_manus_events` / `iter_manus_hitl_resume` 成功尾与 `_finish_cancelled_run` **改为调用它**。模块头记录原落点。 |
| **工作目标** | **能力：** 成功/取消共用一套落盘。 **概念：** 落盘策略与图节点可分离；文件名用 persist_run 而非 finalize。 **边界：** 不删 messages；waiting_hitl/error 仅 mark 未收编。 |
| **如何测试** | `tests/test_graph_phases_p1_persist.py` |
| **完成** | ✅ 2026-12-06；原内联实现已迁入共享函数，调用点仍在 manus（P2 再去掉成功路径双写/改挂节点） |

### P2 — 图内 `persist_run` 节点（成功路径）✅

| 项 | 内容 |
|----|------|
| **做什么** | `summarize → persist_run → END`。节点内调 `persist_run_artifacts`；state 增 `run_id` / `persist_run_done`；manus 成功路径见标记则跳过 flush（取消仍走共享函数）。 |
| **工作目标** | **能力：** 成功跑完必经结束落盘节点。 **概念：** GRAPH-PHASES post 第一刀。 **边界：** 不调大模型。 |
| **如何测试** | `tests/test_graph_phases_p2_node.py` |
| **完成** | ✅ 2026-12-06；单测含「成功落盘恰好一次」 |

### P3 — 取消 / HITL 中断与文档 ✅

| 项 | 内容 |
|----|------|
| **做什么** | 文档写清：取消/HITL waiting **不保证**进图内 `persist_run`，但取消须调同一 `persist_run_artifacts`。知识短文 + 待办/归档。 |
| **工作目标** | **能力：** 读者不会以为 Stop 也会进图内落盘节点。 **边界：** 不把 cancel 强行折进图内节点。 |
| **如何测试** | 知识文清单；`test_stop_run_s1` + phases 单测仍绿。 |
| **完成** | ✅ 2026-12-06；[`../../knowledge/GRAPH-PHASES-结束收尾.md`](../../knowledge/GRAPH-PHASES-结束收尾.md) |

### P4 — 过程「仅内存」事件缓冲 ✅

| 项 | 内容 |
|----|------|
| **做什么** | 开跑 `begin_run_event_log`；stream 中 `mirror_step_logs` + `node` 事件；`persist_run_artifacts` 用 `take_and_finalize_run_event_log` 再 flush。 |
| **工作目标** | 过程逐步进内存 EventLog；结束节点/取消收尾只负责收尾+落盘。 |
| **如何测试** | `tests/test_graph_phases_p4_event_buffer.py` |
| **完成** | ✅ 2026-12-06 |

---

## 5. 涉及文件（预计）

| 路径 | 变更 |
|------|------|
| `app/runtime/finalize.py`（新建） | `persist_run_artifacts` |
| `app/graph/nodes.py` | `make_finalize_node` |
| `app/graph/build.py` | `summarize → finalize → END` |
| `app/graph/state.py` | 可选 `finalize_persisted` |
| `app/manus.py` | 成功/取消改调共享函数；避免双 flush |
| `tests/test_graph_phases_p*.py` | 新建 |
| `doc/knowledge/GRAPH-PHASES-结束收尾.md` | 新建 |
| `待办清单.md` / `已完成归档.md` | 收口更新 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 成功路径双重 flush | P2 明确只留一处；单测计数 |
| 取消进不了节点被误认为丢日志 | P3 文档 + 取消仍调共享函数 |
| finalize 太重拖尾延迟 | 保持异步 `schedule_flush_events`；节点内不跑 LLM |
| 回滚 | 去掉 finalize 边，manus 恢复内联 flush |

---

## 7. 验收清单

- [x] 成功路径：`summarize → persist_run → END`，event log 落盘，task 终态正确  
- [x] 取消路径：仍落盘，且与成功共用 `persist_run_artifacts`  
- [x] 无双写 event log；`run_id` 与开跑一致（若 manus 传入）  
- [x] intake/execute 节点业务未改结构  
- [x] 知识文 + 待办指针更新  

---

## 8. 建议切片口令

1. `同意 GRAPH-PHASES finalize 计划；先做 P1`  
2. `继续 P2` → `收口 P3`  
3. 可选：`做 P4 过程 EventLog 缓冲`

---

## 9. 等待确认

请确认后我再开始编码。若要把 checkpoint 也改成「仅结束写盘」，需另开计划（**本计划明确不做**）。
