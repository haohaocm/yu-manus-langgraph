# MEM-LAYERS：三类记忆（短期 / 会话 / 运行日志）

> 状态：**M0～M4 收口**；**MEM-FACADES F0～F4 收口**（2026-12-06）  
> 写入契约：[`../development/plans/2026-12-06-MEM-LAYERS-三类记忆写入规范.md`](../development/plans/2026-12-06-MEM-LAYERS-三类记忆写入规范.md)  
> 管理类计划：[`../development/plans/2026-12-06-MEM-FACADES-三类记忆管理类.md`](../development/plans/2026-12-06-MEM-FACADES-三类记忆管理类.md)  
> 关联：[ATTEMPT-HIST](ATTEMPT-HIST-本仓库落地.md) · [GRAPH-PHASES](GRAPH-PHASES-结束收尾.md) · [完备投影](完备投影-本仓库落地.md)

---

## 1. 三层定义（统一用词）

| 层 | 白话 | 生命周期 | 主要读者 |
|----|------|----------|----------|
| **短期记忆** | **当前这一轮**（`run_id`）里怎么想的、调了啥、走到哪 | 开跑建立 → 过程追加 → 结束时要么晋升要么丢弃晋升 | 本轮执行 / 调试 |
| **会话记忆** | **这一个对话框**（`thread_id`）里已提交、可供续聊的对话线 | 跨多轮；只在**结束提交**后进入「已确认会话」 | 用户续聊 / 模型近窗 |
| **运行日志** | 审计总历史：节点/步骤/终态时间线，成功取消都留 | 结束节点（含取消收尾）**统一 flush** | 排障 / 对账 |

**不要混用：**

- 「短期」≠ 整个对话框历史。  
- 「会话」≠ 本轮思维链。  
- 「运行日志」≠ checkpoint 里的 `messages` 原文（见 §3）。

---

## 2. 写入契约（核心）

```text
开跑 (新 run_id)
  → 短期：清空/新桶，过程中持续追加
  → 运行日志：可开始缓冲事件（已有 P4）
  → 会话：不把本轮未提交内容当成「已确认会话」

正常结束 → persist_run
  → 运行日志：flush
  → 短期 → 晋升：本轮应留下的对话进入会话提交面
  → 短期工作区关闭（本轮结束）

取消结束 → 同一收尾入口
  → 运行日志：flush
  → 短期：不晋升（suppress；表面不可见）
  → 会话提交面：不增加本取消轮
```

### 「结束写入会话」到底指什么

| 说法 | 是否正确 |
|------|----------|
| 结束节点做**会话晋升/提交**（产品语义上的「写入会话记忆」） | ✅ |
| 禁止执行过程中往 LangGraph checkpoint 写 `messages` | ❌ 会破坏 HITL / 崩溃恢复 |
| 运行日志主要在结束节点落盘 | ✅（过程可缓冲） |

口诀：**过程可以落库；会话要等提交；取消只留审计、不晋升表面。**

---

## 3. 与现有字段对照

| 字段 / 产物 | 归属 | 过程写？ | 结束节点？ | 说明 |
|-------------|------|----------|------------|------|
| `run_id` | 短期身份 | 开跑写 | 可原样带回 | 本轮钥匙 |
| `step_logs` | **短期** | ✅ 节点追加 | 编进运行日志内容 | 过程痕迹 |
| 本轮 AI / Tool 消息 | 短期轨迹（未提交前） | ✅ `add_messages` | 正常则晋升进会话表面 | checkpoint 可能中途已有物理记录 |
| `plan*` / `last_eval` 等 | **短期**（本轮任务态） | ✅ | 可选随晋升保留摘要 | MVP 视为短期一部分 |
| `messages`（checkpoint 全文） | **完整账本**（会话原文仓库） | ✅ 节点级 | 不在此「唯一写入」 | ≠ 运行日志；派生会话表面用 |
| `suppressed_run_ids` | 会话提交策略 | 取消收尾 append | ✅ | 取消轮不进表面 |
| `committed_run_ids` | 会话已提交集合 | — | ✅ 正常晋升写入 | 与 suppress 互斥；投影用 |
| `rolling_summary` / pointers | **会话投影派生**（压缩副产物） | reason 时更新 | 不替代会话原文 | 会话太长时压 older |
| Event log jsonl | **运行日志** | 可缓冲 | ✅ flush | 审计总历史 |
| `task_store` 终态 | 运行/任务名片 | — | ✅ `mark_finished` | 与日志同属收尾 |
| 工具写出的工作区文件 | **产物** | 工具当时写 | 结束可登记路径 | 不进三类记忆正文 |
| 跨会话长期记忆 | **LONG-MEM**（另册） | 规则/偏好文件 | 见 [`LONG-MEM-跨会话记忆.md`](LONG-MEM-跨会话记忆.md)；≠ Session |

**完整账本 vs 运行日志：**  
都是「留底」，但形态不同——账本是消息对象链；运行日志是事件时间线。M0 起二者**不要合并成一个词**。

---

## 4. 两条路径（正常 / 取消）

### 正常结束

```text
短期过程写 → summarize（可选）→ persist_run
  ├─ flush 运行日志
  ├─ 本 run 晋升 → 会话表面可见
  └─ 续聊投影：含本轮已提交内容（+ 摘要旁注）
```

### 取消结束

```text
短期过程写（可能已进 checkpoint）→ 取消收尾
  ├─ flush 运行日志（总历史仍有）
  ├─ 本 run → suppressed（不晋升）
  └─ 续聊投影：表面像本轮没进会话；短期作废
```

与 ATTEMPT-HIST 一致：**不是物理没写过，而是不晋升、近窗滤掉。**

---

## 5. 和投影的关系

```text
喂模型的近窗
  = 已提交会话记忆（经 filter / 晋升规则）
  ∪ 当前仍在跑的本轮短期（若需要看见正在执行的上下文）
  ∪ 压缩副产物（rolling_summary / pointers）
```

组装点仍在 `build_model_context`（reason 前）；M3 再把契约接到代码。

---

## 6. 本仓库代码落点（只读地图，M0 不改代码）

| 区域 | 角色 |
|------|------|
| `app/runtime/ingress.py` | 开跑发 `run_id`；短期初值 |
| 图节点 `reason` / `tools` / … | 短期过程追加 |
| `app/runtime/persist_run.py` · `persist_run` 节点 | 结束：运行日志 +（M2）会话晋升 |
| `app/manus.py` · `_finish_cancelled_run` | 取消：日志 + 不晋升 |
| `app/context/surface.py` / `project.py` | 表面过滤与投影 |

---

## 7. 代码落点（M1～M3）

| 项 | 说明 |
|----|------|
| `memory_layers.py` | 短期名单与开跑重置 |
| `persist_run_artifacts` | 正常 → `committed_run_ids`；取消 → `suppressed_run_ids`；均 flush 日志 |
| `filter_surface_messages` / `build_model_context` | 表面 = 已提交 ∪ 当前 run；suppress 优先 |
| `reason` | 投影传入 committed / current / suppressed |
| HITL resume | **不**整表重置短期；**复用**本轮 `run_id`（不新发号） |

单测：`tests/test_mem_layers_m*.py`

## 8. M0 验收（文档）

- [x] 三类定义与生命周期写清  
- [x] 对照表含：`messages` / `step_logs` / event log / `suppressed_run_ids` / `rolling_summary` / `plan*`  
- [x] 正常 / 取消两条路径各一行流程  
- [x] 写明：结束写会话 = 晋升/提交 ≠ 禁止过程 checkpoint  

**MEM-LAYERS 写入契约已收口。** 接线测：`tests/test_mem_layers_m4_wiring.py`。  
**下一步：** 按 MEM-FACADES 实现三门面类（见下节 F0 定稿）。

---

## 9. 管理类接口定稿（MEM-FACADES F0）

> **口诀：** facade = 统一 API；**不是**新建「会话内容表」。正文仍在 checkpoint `messages`。  
> **查询会话** = `SessionMemory.surface_messages(...)`（已提交 ∪ 当前 run，去掉 suppress）。

### 9.1 包位置（F1 起创建）

`app/context/memories/`：

| 模块 | 类名 |
|------|------|
| `short_term.py` | `ShortTermMemory` |
| `session.py` | `SessionMemory` |
| `run_log.py` | `RunLogMemory` |

旧 `memory_layers.short_term_reset_values` 等保留为薄委托，避免一次拆光。

### 9.2 `ShortTermMemory`（短期）

| 方法 | 签名意图 | 说明 |
|------|----------|------|
| `for_new_run` | `(run_id: str) -> dict` | 开跑/续聊重置 patch（= 现 `short_term_reset_values`） |
| `from_state` | `(state: Mapping) -> ShortTermMemory` | 只读视图 |
| `as_state_patch` | `() -> dict` | 需要写回时的字段子集 |
| `close` | `() -> None` | 语义关闭本轮；**不**负责晋升 |

**非目标（F1）：** 暂不强制每个节点只通过该类追加 `step_logs`。

### 9.3 `SessionMemory`（会话）

| 方法 | 签名意图 | 说明 |
|------|----------|------|
| `from_state` | `(state: Mapping) -> SessionMemory` | 包装 messages / committed / suppressed |
| `promote` | `(run_id: str) -> SessionMemory` | 幂等加入 `committed_run_ids` |
| `suppress` | `(run_id: str) -> SessionMemory` | 幂等加入 `suppressed_run_ids` |
| `raw_messages` | `() -> list` | 完整账本副本 |
| `surface_messages` | `(current_run_id: str = "") -> list` | 表面近窗素材（过滤后） |
| `as_state_patch` | `() -> dict` | 写回 committed / suppressed 等 |

**非目标：** MVP 不新建第二份消息存储；「写入会话」= **promote（提交可见）** + 账本里已有消息。

### 9.4 `RunLogMemory`（运行日志）

| 方法 | 签名意图 | 说明 |
|------|----------|------|
| `begin` | `(run_id, prompt) -> RunLogMemory` | 无缓冲则 `begin_run_event_log`；**已有则续用** |
| `append` | `(event_type, **payload)` | 委托 `append_run_event` |
| `mirror_step_logs` | `(run_id, step_logs)` | 委托现有 mirror |
| `flush_via_persist` | `(**persist_kwargs) -> dict` | 委托 `persist_run_artifacts` |

**HITL：** 同 `run_id` 再次 `begin` **不得**清空已有缓冲（与「复用 run_id」一致）。

### 9.5 F0～F4 验收

- [x] 三类公开方法名钉死  
- [x] 写明：无独立会话内容表；查询 = `surface_messages`  
- [x] HITL 下 RunLog.begin 续用缓冲  
- [x] 包路径与类名确定  
- [x] F1：`ShortTermMemory.for_new_run` → ingress 开跑/续聊  
- [x] F2：`SessionMemory.promote/suppress/surface` → persist / 查询  
- [x] F3：`RunLogMemory.begin/flush_via_persist` → ingress / manus / persist 节点  
- [x] F4：`make_reason_node` 先 `surface_messages` 再近窗  

**调用约定（落地后）：**

| 场景 | 优先入口 |
|------|----------|
| 开跑短期重置 | `ShortTermMemory.for_new_run` |
| 查会话近窗 | `SessionMemory.surface_messages` |
| 正常/取消晋升策略 | `SessionMemory.promote` / `suppress`（persist 内） |
| 审计 begin/flush | `RunLogMemory.begin` / `flush_via_persist` |

旧 `short_term_reset_values` / `filter_surface_messages` / `persist_run_artifacts` 仍可直接调用（薄层兼容）。
