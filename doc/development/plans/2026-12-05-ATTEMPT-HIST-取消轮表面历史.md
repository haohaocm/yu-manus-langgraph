# ATTEMPT-HIST：取消 attempt 不进工作历史

> 日安排 T2：[`2026-12-05-今日工作安排.md`](2026-12-05-今日工作安排.md)  
> 依赖：[`2026-12-05-RUN-ID-运行身份.md`](2026-12-05-RUN-ID-运行身份.md)（已收口）  
> 关联 post：[`2026-12-05-GRAPH-PHASES-结束收尾节点.md`](2026-12-05-GRAPH-PHASES-结束收尾节点.md)（`persist_run` 已落地）  
> 产品对齐：主动 Stop 的本轮 **不进工作/表面历史**；**总历史（事件日志等）仍保存**。  
>  
> **状态（2026-12-06 修订）：** 按用户方案更新控制流——取消发现旗标后尽量进入**结束节点（中断态）**；结束节点同时承担正常结束 / 中断两种 outcome。  
> 此前曾 ⏸ 延后并回退 H1；本文为**现行计划**，确认后从 H1 重新编码。

---

## 1. 背景与目标

### 要解决什么

用户中途 Stop 后，该轮已写入图状态的用户句 / 半截 AI·工具消息，续聊时仍可能进入 **近窗投影**（`build_model_context`），污染「工作历史」。  
大厂常见：attempt 留底；表面历史由投影 derive。

### 目标（白话）

- **工作历史 / 表面历史**：取消轮默认 **不可见、不参与** 续聊上下文。  
- **总历史**：event log（及 checkpoint 原始 `messages`）**仍保留**，可用 `run_id` 对照。  
- **控制流**：取消与正常结束都尽量收束到 **同一结束落盘节点**（`persist_run`），用 **status / outcome** 区分：
  - `completed`（或既有终态）→ 正常结束：flush log；**不** suppress 本 run  
  - `cancelled`（中断任务）→ flush log；**登记 suppress**；表面历史滤掉本 run  

### 非目标

- 不物理删除 checkpoint / 不「假装没发生」。  
- 不做完整 event-sourced 会话重构、不做 CA-8 壳。  
- 默认只覆盖 **用户主动 cancelled**；`error` / 失败是否同等隐藏：本版仍不做。  
- 不改 HITL 批准/拒绝语义（HITL waiting ≠ 本项取消）。  
- 「进了中断结束节点」**不等于**自动不进对话史——必须 **suppress + 投影过滤**（见 §3）。

---

## 2. 现状（相对初版已变）

| 点 | 现状 |
|----|------|
| 取消 | 仍以 **stream 循环**查旗标为主；`_finish_cancelled_run` → `persist_run_artifacts`；常 **进不了** 图内 `persist_run` |
| 结束节点 | ✅ 已有 `summarize → persist_run → END`（成功路径） |
| EventLog | ✅ 过程缓冲 + 结束 flush（GRAPH-PHASES P4） |
| 投影 | **无**按 run 过滤表面历史 |
| 打标 / suppress | H1 曾做后**已回退**；state 无 `suppressed_run_ids`；用户消息未系统打 `run_id` |

缺口：表面过滤 + 取消元数据落库；以及取消路径与 **图内结束节点**对齐。

---

## 3. 推荐方案（用户方案 + 工程补强）

### 3.1 控制流（修订重点）

```text
执行中（reason / tools 后等协作点）发现 cancel 旗标
  → 写入 status=cancelled 等终态字段
  → 路由到 persist_run（中断 outcome）     ← 尽量图内收口
       ├─ flush event log（总历史）
       ├─ mark_finished(cancelled)
       └─ append 本 run_id → suppressed_run_ids
  → END / SSE cancelled+done

成功路径（不变主链）
  → … → summarize → persist_run（正常 outcome）→ END
       └─ flush；不 suppress
```

**兼容兜底：** 若图已无法继续（stream 外过早打断、无 checkpointer 等），`_finish_cancelled_run` 仍调**同一套**「persist + suppress」函数，避免两套语义。

**检查点建议（实现时选定，默认）：**

- 优先：现有 stream 消费循环发现取消后，尽量 `update_state` + 走/模拟 persist 收尾（或图内条件边到 `persist_run`）。  
- 增强：`reason`（及可选 tools 出口）读旗标，条件路由 `persist_run`（跳过 summarize 长总结）。  
- MVP 不要求每个节点都查旗标；**至少一处可靠进入中断收尾**。

### 3.2 表面历史（仍必须）

```text
开跑 → 用户消息打 run_id；state.run_id；suppressed_run_ids 初始 []
取消收尾 → suppressed_run_ids += [run_id]
续聊投影 → filter_surface_messages(...) 后再 build_model_context
```

结束节点只写 `cancelled` **不够**；必须登记 suppress + 过滤。

### 3.3 打标策略（默认不变）

| 方案 | 做法 |
|------|------|
| **默认 MVP** | HumanMessage `additional_kwargs.run_id` + `suppressed_run_ids` + 「从被抑 Human 到下一可见 Human」整段过滤 |

---

## 4. 步骤表

### H0 — 范围确认

| 项 | 内容 |
|----|------|
| **做什么** | 仅 `cancelled` 隐藏；失败/error 不做；无原始历史 UI。接受「结束节点双 outcome + suppress」。 |
| **完成** | ✅ 早先口头确认；2026-12-06 控制流修订与用户方案对齐 |

### H1 — State / 账本 + 消息打标

| 项 | 内容 |
|----|------|
| **做什么** | 恢复/重做：`suppressed_run_ids`；ingress 用户消息打 `run_id`；fresh `[]`；续聊不覆盖名单、重置本轮 `run_id`。 |
| **工作目标** | 每轮用户句可归属 run；取消名单有字段。 **边界：** 不删 messages。 |
| **如何测试** | `tests/test_attempt_hist_h1_tag.py` |
| **完成** | ✅ 2026-12-06 重做：`suppressed_run_ids` + 用户消息 `additional_kwargs.run_id` |

### H2 — 中断 / 正常 结束收尾统一（含 suppress）

| 项 | 内容 |
|----|------|
| **做什么** | 扩展 `persist_run` / `persist_run_artifacts`（或紧邻助手）：  
  - **正常：** 现有 flush；不写 suppress。  
  - **中断 `cancelled`：** flush + 将 `run_id` **append** 到 `suppressed_run_ids`（`update_state` 或节点返回 patch）。  
  打通取消发现 → 进入该收尾（图内路由优先，manus 兜底）。取消路径 **跳过** summarize 长总结（轻量 answer 可保留）。 |
| **工作目标** | **能力：** 一个结束收口，两种状态；中断必 suppress + 落盘。 **概念：** 中断结束节点 ≠ 自动清对话，要写名单。 **边界：** HITL waiting 不当事取消。 |
| **如何测试** | `tests/test_attempt_hist_h2_suppress.py`：取消后 state 含 suppressed；log 仍有；成功路径 suppressed 不增本 run。 |
| **完成** | ✅ 2026-12-06：`persist_run_artifacts` 双 outcome + suppress；节点 / `_finish_cancelled_run`；cancelled→persist_run 路由 |

### H3 — 表面过滤接入投影

| 项 | 内容 |
|----|------|
| **做什么** | `filter_surface_messages`；接入 `build_model_context` / reason 投影前。规则同前（按 Human `run_id` ∈ suppressed 切段）。 |
| **工作目标** | 续聊近窗看不到取消轮。 |
| **如何测试** | `tests/test_attempt_hist_h3_filter.py` |
| **完成** | ✅ 2026-12-06：`filter_surface_messages` + `build_model_context` / reason 接入 |

### H4 — 接线回归 + 知识/待办

| 项 | 内容 |
|----|------|
| **做什么** | 假模型：开跑→取消→再续聊；知识文更新控制流图；待办/归档；指针挪走。 |
| **如何测试** | `pytest tests/test_attempt_hist_*.py` + stop_run / phases 相关不回归。 |
| **完成** | ✅ 2026-12-06：接线测 + [`ATTEMPT-HIST-本仓库落地.md`](../../knowledge/ATTEMPT-HIST-本仓库落地.md)；待办/归档收口 |

---

## 5. 涉及文件（预计）

| 路径 | 变更 |
|------|------|
| `app/graph/state.py` | `suppressed_run_ids` |
| `app/runtime/ingress.py` | 用户消息打 `run_id`；名单初始化 |
| `app/runtime/persist_run.py` / `nodes.make_persist_run_node` | cancelled 时写 suppress；双 outcome |
| `app/manus.py` / 路由 | 取消→结束收尾；兜底 `_finish_cancelled_run` 同步 suppress |
| `app/graph/nodes.py`（可选） | reason 查旗标后路由 `persist_run` |
| `app/context/surface.py` 或 `project.py` | 过滤 |
| `tests/test_attempt_hist_h*.py` | 新建 |
| `doc/knowledge/ATTEMPT-HIST-本仓库落地.md` | 新建 |
| `待办清单.md` / 归档 | 收口更新 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 取消仍进不了图内节点 | 保留 manus 兜底同一 suppress+persist |
| 误以为 status=cancelled 即表面干净 | H3 强制过滤；知识文写清 |
| 取消还跑 summarize 浪费/污染 | 中断路径跳过 summarize |
| 双写 suppress | 节点与兜底用同一函数，幂等 append |
| 回滚 | 过滤 no-op；去掉 suppress 写入 |

---

## 7. 验收清单

- [x] 主动取消后，**事件 log 仍有**该 `run_id`  
- [x] 取消收尾后 state 中 **`run_id ∈ suppressed_run_ids`**  
- [x] 同线程再续聊，**投影不含**取消轮  
- [x] 正常完成轮次仍在工作历史；**不**被误 suppress  
- [x] 取消路径尽量经结束收尾（图内或统一函数）；与成功共用落盘入口  
- [x] 单测 + 知识/待办更新  

---

## 8. 建议切片口令

1. `同意修订后的 ATTEMPT-HIST 计划；先做 H1`  
2. `继续 H2` → `继续 H3` → `收口 H4`  

---

## 9. 状态

**H0～H4 已收口（2026-12-06）。** 落地见 [`ATTEMPT-HIST-本仓库落地.md`](../../knowledge/ATTEMPT-HIST-本仓库落地.md)。
