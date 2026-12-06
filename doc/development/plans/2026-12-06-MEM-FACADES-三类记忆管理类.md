# MEM-FACADES：三类记忆管理类（短期 / 会话 / 运行日志）

> 前置：[`2026-12-06-MEM-LAYERS-三类记忆写入规范.md`](2026-12-06-MEM-LAYERS-三类记忆写入规范.md)（M0～M4 已收口；写入契约与字段已有）  
> 知识：[`../../knowledge/MEM-LAYERS-三类记忆.md`](../../knowledge/MEM-LAYERS-三类记忆.md)  
> 用户目标：用**三个管理类**统一读写，查询会话时心智上「只问会话记忆」；底层可先继续用 checkpoint / EventLog，不强制新库。

---

## 1. 背景与目标

### 要解决什么

MEM-LAYERS 已把**语义与写入时机**定清，但代码仍散落：

| 层 | 现状碎片 |
|----|----------|
| 短期 | `SHORT_TERM_KEYS` + `short_term_reset_values`；节点各自改 `step_logs` / `plan*` |
| 会话 | `messages` + `committed_run_ids` / `suppressed_run_ids` + `filter_surface_messages` |
| 运行日志 | `EventLog` / `begin_run_event_log` / `persist_run_artifacts` 多点直接调 |

读者无法对着一个类问：「会话里有什么？」「本轮短期怎么追加？」「日志怎么 flush？」

### 目标（白话）

新增三个**门面类（facade）**，把现有能力收拢成清晰 API：

1. **`ShortTermMemory`**：本轮 `run_id` 的工作区（重置、读补丁、结束关闭）。  
2. **`SessionMemory`**：线程级会话视图（晋升、抑制、取表面消息 / 原文账本）。  
3. **`RunLogMemory`（或 `RunAuditLog`）**：本轮审计日志（开跑缓冲、追加、结束 flush）；内部委托现有 `EventLog`。

**能力落地后：**

- 开跑 / 结束 / 投影优先通过这三类，而不是到处直接摸字段名。  
- 「查询会话」→ `SessionMemory.surface_messages(...)`（或等价方法）。  
- **不**要求本刀新建 SQL「会话内容表」；正文仍可来自 `messages`，类负责组织与策略。

### 非目标

- 不换成独立向量库 / 长期记忆（仍是待办 `LONG-MEM`）。  
- 不禁止 checkpoint 过程写 `messages`（HITL/恢复硬约束不变）。  
- 不重写摘要算法、不拆图结构。  
- 不一刀切删掉旧函数名（可保留薄委托，避免大爆炸重构）。  
- 本刀不强制所有节点立刻只通过 ShortTerm 追加 `step_logs`（可分步挂接）。

---

## 2. 现状

| 能力 | 已有 | 缺口 |
|------|------|------|
| 术语与契约 | MEM-LAYERS 知识文 + 计划 | 无类级 API |
| 短期字段 | `memory_layers.py` | 无「本轮对象」生命周期封装 |
| 表面过滤 | `surface.py` | 未以 SessionMemory 名义对外 |
| 投影 | `project.py` | 仍直接吃 suppress/committed 参数 |
| 审计 | `events.py` + `persist_run.py` | 无统一 RunLog 门面 |
| HITL | 已复用 `run_id` | 门面需写清「同一 attempt」 |

---

## 3. 推荐类职责与接口形状（设计稿）

建议目录：`app/context/memories/`（或继续放 `app/context/` 下三文件）。

### 3.1 `ShortTermMemory`

**要达成：** 代码能回答「本轮短期有哪些、如何重置、结束怎么关」。

**关键概念：** 短期 = 当前 `run_id` 的 scratch；不是会话全文。

**建议 API（示意）：**

| 方法 | 作用 |
|------|------|
| `ShortTermMemory.for_new_run(run_id) -> patch` | 等价 `short_term_reset_values` |
| `from_state(state) -> ShortTermMemory` | 只读视图：`run_id` / `step_logs` / `plan` 等 |
| `as_state_patch() -> dict` | 写回图 state 用 |
| `close()` | 语义关闭本轮（文档+可选清空辅助）；真正晋升交给 Session |

**输入/输出：** 入参 state 或 run_id；出参 dict patch 或视图对象。  
**边界：** 不负责 flush 磁盘；不负责改 `messages` 账本策略。  
**前后关系：** 开跑用它；结束时 Session.promote 读 `run_id`。

### 3.2 `SessionMemory`

**要达成：** 「会话内容」有一个统一入口；查询近窗只问它。

**关键概念：** 会话正文仍在账本 `messages`；本类管**提交面 + 查询**。

**建议 API（示意）：**

| 方法 | 作用 |
|------|------|
| `from_state(state) -> SessionMemory` | 包装 messages / committed / suppressed |
| `promote(run_id)` / `suppress(run_id)` | 幂等更新名单（委托现有 append_*） |
| `raw_messages()` | 完整账本（只读列表副本） |
| `surface_messages(current_run_id="")` | 委托 `filter_surface_messages` |
| `apply_to_state() -> dict` | 返回 committed/suppressed 等写回 patch |

**输入/输出：** state 片段 → 过滤后的消息列表或 patch。  
**边界：** MVP **不**新建第二份消息拷贝表；「写入会话」= promote + 账本中已有消息可见。  
**前后关系：** persist_run 正常/取消调 promote/suppress；reason 投影调 surface_messages。

### 3.3 `RunLogMemory`（运行日志管理）

**要达成：** 审计日志开跑/追加/结束一条龙，调用方不直接散落 `events` API。

**关键概念：** 运行日志 ≠ messages；成功取消都留。

**建议 API（示意）：**

| 方法 | 作用 |
|------|------|
| `begin(run_id, prompt)` | 委托 `begin_run_event_log`；已存在则续用（对齐 HITL） |
| `mirror_steps` / `append(...)` | 委托现有缓冲 API |
| `flush_via_persist(...)` | 委托 `persist_run_artifacts`（或返回「请 persist」所需参数） |

**边界：** 不重新实现 jsonl 格式；落盘策略仍以结束节点为准。  
**前后关系：** ingress / manus / persist_run 逐步改走门面。

---

## 4. 步骤表

### F0 — 接口定稿（可与知识文同步）

| 项 | 内容 |
|----|------|
| **做什么** | 在计划/知识中钉死三<fim-middle>类公开方法名、非目标（无独立内容表）；确认 HITL 复用 run_id 下的 begin 语义。 |
| **工作目标** | **能力：** 实现前不吵接口。 **概念：** facade ≠ 新存储。 **边界：** 只文档。 **交给：** F1。 |
| **如何测试** | 文档评审：三张 API 表 + 「查询会话 = surface_messages」一句话。 |
| **完成** | ✅ 2026-12-06：接口写入 [`MEM-LAYERS-三类记忆.md`](../../knowledge/MEM-LAYERS-三类记忆.md) §9 |

### F1 — `ShortTermMemory` 落地并挂 ingress

| 项 | 内容 |
|----|------|
| **做什么** | 实现类；`build_fresh/resume_invoke_input` 改为调用该类重置；保留 `short_term_reset_values` 为薄委托。 |
| **工作目标** | **能力：** 开跑/续聊只通过短期类重置。 **I/O：** `for_new_run(run_id)->dict`。 **边界：** 暂不改每个节点的 step_logs 追加。 **依赖：** F0。 |
| **如何测试** | `tests/test_mem_facades_f1_short_term.py`；旧 mem_layers / ingress 单测不回归。 |
| **完成** | ✅ 2026-12-06 |

### F2 — `SessionMemory` 落地并挂过滤 / persist 晋升

| 项 | 内容 |
|----|------|
| **做什么** | 实现类；`filter_surface_messages` 可由其调用；`persist_run` / `_finish_cancelled_run` 的 committed/suppress 经 `promote`/`suppress`；`build_model_context` 可接受 SessionMemory 或仍收名单但内部走 Session。 |
| **工作目标** | **能力：** 「查会话」有单一入口 `surface_messages`。 **概念：** 晋升=改提交名单，不是拷贝表。 **边界：** 不新建 DB 表。 **依赖：** F1（可并行思想，编码建议 F1 后）。 |
| **如何测试** | `tests/test_mem_facades_f2_session.py`：promote 后 surface 可见；suppress 后不可见；与 attempt-hist / mem-layers 用例对齐。 |
| **完成** | ✅ 2026-12-06 |

### F3 — `RunLogMemory` 落地并挂开跑 / 结束

| 项 | 内容 |
|----|------|
| **做什么** | 包装 EventLog 缓冲与 persist flush；ingress `begin`、persist/取消收尾走门面；HITL resume 续用缓冲语义保持。 |
| **工作目标** | **能力：** 日志生命周期可读。 **边界：** 不改 jsonl schema。 **依赖：** F2 可部分并行，收口时再挂 manus。 |
| **如何测试** | `tests/test_mem_facades_f3_run_log.py`：begin→append→flush；同 run_id 二次 begin 不丢缓冲（HITL）。 |
| **完成** | ✅ 2026-12-06 |

### F4 — reason 投影改走 SessionMemory + 文档/待办收口

| 项 | 内容 |
|----|------|
| **做什么** | `make_reason_node` 用 SessionMemory.surface → `build_model_context`；更新 MEM-LAYERS 知识「管理类」一节；待办/归档；全量 `test_mem_*` / attempt-hist 回归。 |
| **工作目标** | **能力：** 模型入口与会话门面一致。 **边界：** 摘要算法不动。 |
| **如何测试** | `pytest tests/test_mem_facades_*.py tests/test_mem_layers_*.py tests/test_attempt_hist_*.py`。 |
| **完成** | ✅ 2026-12-06 |

---

## 5. 涉及文件（预计）

| 路径 | 变更 |
|------|------|
| `app/context/memories/short_term.py` 等 | **新建** 三类门面 |
| `app/context/memory_layers.py` | 改为委托或保留兼容导出 |
| `app/runtime/ingress.py` | 开跑走 ShortTerm / RunLog.begin |
| `app/runtime/persist_run.py` / `nodes.py` / `manus.py` | 结束走 Session.promote/suppress + RunLog.flush |
| `app/context/surface.py` / `project.py` | Session 调用或被 Session 调用 |
| `doc/knowledge/MEM-LAYERS-三类记忆.md` | 增「管理类」章节 |
| `tests/test_mem_facades_f*.py` | 新建 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 大重构一次改太面 | 按 F1→F4 切片；旧函数保留委托 |
| 误解「Session 类 = 必须新建表」 | F0/知识文写死：MVP 门面 + 原 messages |
| HITL 二次 begin 丢日志 | RunLog.begin 检测已有缓冲则续用（已有先例） |
| 回滚 | 门面变回直接调用旧 API；删除 memories 包 |

---

## 7. 验收清单

- [x] 三类类存在且文档有 API 表  
- [x] 开跑短期重置走 `ShortTermMemory`  
- [x] 查询表面走 `SessionMemory.surface_messages`（或等价）  
- [x] 正常结束 promote、取消 suppress 走 Session  
- [x] 运行日志 begin/flush 走 `RunLogMemory`  
- [x] HITL 同 run_id 不新发号、不误清缓冲  
- [x] 相关单测全绿；待办/归档更新  

---

## 8. 建议切片口令

1. `同意 MEM-FACADES 计划；先做 F0`（只定接口/文档）  
2. `继续 F1` → `继续 F2` → `继续 F3` → `收口 F4`  

---

## 9. 等待确认

计划已按「三门面类统一管理、底层暂不新建会话内容表、委托现有 EventLog/过滤/晋升」起草。  
**请确认后我再开始编码（建议先 F0）。**
