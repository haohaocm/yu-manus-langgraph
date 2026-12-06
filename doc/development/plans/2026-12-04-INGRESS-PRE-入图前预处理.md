# 开发计划：INGRESS-PRE（入图前集成预处理骨架）

> 状态：✅ **I0～I3 收口完成**  
> 落地：[`../../knowledge/INGRESS-PRE-本仓库落地.md`](../../knowledge/INGRESS-PRE-本仓库落地.md)  
> 日安排：[`2026-12-04-今日工作安排.md`](2026-12-04-今日工作安排.md)  
> 关联：[`2026-12-04-STOP-RUN-运行取消.md`](2026-12-04-STOP-RUN-运行取消.md)（开跑 `clear_cancel` 收口进本管道）  
> **易混澄清：** 本次 **不是** 把 rewrite/clf 收成图内预处理子图；那是待办 **GRAPH-PHASES**（后续）。本次只做 **图外** `prepare_ingress`。  
> **定位：** 图外 = 校验 / 规范化 / 开跑准备（门卫），不是图内智能预处理。

---

## 1. 背景与目标

### 要解决什么

`run_manus` / `iter_manus_events` 开跑前已有零散准备（如 T1 的 `clear_cancel`），后续还会加校验、限流、（可选）run_id 等。  
若继续散落在 manus 各入口，难维护。  

**INGRESS-PRE** = **进图之前**的统一函数管道：准备上下文、清取消旗标、轻量校验；**通过后才** `graph.stream` / `invoke`。

### 非目标（本计划不做）

- **不把** `query_rewrite` / `plan_clf` **挪出图外**塞进 INGRESS（见文末「与图内入口的关系」）  
- 不做服务端半截 STITCH、不做限流实现（可留 hook）  
- 不改 CA-8；不做 RUN-ID 完整方案（可预留字段）  
- 不合并成 LangGraph「超级预处理节点」  

---

## 2. 现状

| 项 | 现状 |
|----|------|
| 图内入口 | `START → query_rewrite → plan_clf → (plan)? → reason…`（[`build.py`](../../../app/graph/build.py)） |
| 图外开跑 | [`manus.py`](../../../app/manus.py) 内直接 `clear_cancel`、组 `graph_input`、再 stream |
| 取消 | registry + `/agent/cancel` 已有；开跑清理在 manus 内 |

```text
目标：
  HTTP/门面 → prepare_ingress(...) → graph.stream/invoke
                  ↑ 本计划
  图内仍：query_rewrite → plan_clf → …
```

---

## 3. 概念冻结（确认即按此做）

| 点 | 约定 |
|----|------|
| 形态 | **函数管道**，包路径建议 `app/runtime/ingress.py`（与 `cancel_registry` 同包） |
| 主 API | `prepare_ingress(thread_id, *, message, max_steps, …) -> IngressContext` |
| IngressContext | 见下方 **§3.1 字段表**（I0 已冻结） |
| 短电路 | MVP **不做** 半截 wait；空 message 等仍主要由 API 层 422；ingress 内做 strip/默认值 |
| 与 rewrite/clf | **仍留在图内** |
| 多次输入/半截 | **不在 I1**：前端 **FE-STITCH**；服务端缓冲默认不做 |
| 挂载点 | `iter_manus_events`、`run_manus`；HITL resume 可用精简路径只 `clear_cancel` |

建议口令（I1）：  
`同意做 I1；按 §3.1 字段表实现 prepare_ingress`

### 3.1 IngressContext 字段表（I0 推荐 · 兼顾后续）

**本次 I1 必填（实现）：**

| 字段 | 类型 | 含义 | 备注 |
|------|------|------|------|
| `thread_id` | `str` | 会话/checkpoint 键 | 空则 `new_thread_id()` |
| `thread_is_new` | `bool` | 本次是否新建 tid | 便于日志/SSE |
| `message` | `str` | 规范化后的用户文本 | strip；不做语义改写 |
| `max_steps` | `int` | 本轮步数上限 | `None`→settings 默认 |
| `cancel_cleared` | `bool` | 已对该 tid `clear_cancel` | 开跑必为 True |
| `graph_input` | `dict` | 可直接喂给图的输入 | 新会话用完整 `_fresh_input` 形；续聊仅增量 messages 块由 manus 结合 checkpoint 决定——见下 |
| `run_id` | `str` | **本轮执行 id** | I1 即生成 UUID，便于日志；**cancel 仍按 thread_id**（完整按 run 取消 = 待办 RUN-ID） |

**续聊时 `graph_input`：**  
- `prepare_ingress` 产出「本轮用户消息 + 运行参数」；  
- 若 `resumed`，manus 仍组「只追加 HumanMessage」的增量（与现逻辑一致），Context 可提供 `user_message_input` 小字典 + `fresh_graph_input` 两种，或由 `mode: new|resume` 字段区分。I1 建议：

| 字段 | 类型 | 含义 |
|------|------|------|
| `resume` | `bool` | 调用方传入或 ingress 根据「是否已有 checkpoint」由 manus 传入 |
| `invoke_input` | `dict` | **最终**传给 `invoke`/`stream` 的那一包（新跑=full state；续聊=增量） |

为让 ingress 能拼 `invoke_input`，`prepare_ingress(..., *, resume: bool)` 由 manus 先判断 `thread_has_state` 再传入（I2 接线时）。I1 单测可只测 `resume=False` 的 full input。

**预留（I1 可声明字段默认空，不实现逻辑）：**

| 字段 | 用途（后续） |
|------|----------------|
| `user_id` / `auth` | 鉴权 |
| `rate_limit_ok` | 限流 |
| `client_meta` | UA、请求来源 |
| `stitch_parts` | 若将来做服务端多段合并（默认不走） |

---

## 4. 步骤表

### I0 — 冻结 IngressContext 与分工说明 ✅

| | |
|--|--|
| **做什么** | 定字段表；写清「图外 INGRESS vs 图内 rewrite/clf」 |
| **完成** | §3.1 字段表；定位=校验/规范化/开跑准备；多次输入不归 I1 |

### I1 — 实现 `prepare_ingress` + 单测 ✅

| | |
|--|--|
| **做什么** | 按 §3.1：生成 `run_id`、定 `thread_id`、`clear_cancel`、设 `max_steps`、规范化 `message`、拼 `invoke_input`（至少新会话 full） |
| **完成** | `app/runtime/ingress.py`；`tests/test_ingress_i1.py` |

### I2 — 挂到 manus 门面 ✅

| | |
|--|--|
| **做什么** | `iter_manus_events` / `run_manus` 改为先 `prepare_ingress`；去掉重复的手写 `clear_cancel` |
| **完成** | manus 开跑走 ingress；HITL 用 `prepare_hitl_resume`；STOP-RUN / phase3 回归 |

### I3 — 文档收口 ✅

| | |
|--|--|
| **做什么** | `doc/knowledge/INGRESS-PRE-本仓库落地.md`（短）；待办勾 T2；交叉链 STOP-RUN / QUERY-REWRITE |
| **完成** | 知识文 + README 索引；待办 T2 收口；验收勾选 |

---

## 5. 涉及文件（预计）

| 路径 | 动作 |
|------|------|
| `app/runtime/ingress.py` | 新增 |
| `app/runtime/__init__.py` | 导出 |
| `app/manus.py` | 入口改走 prepare |
| `tests/test_ingress_i1.py` 等 | 新增 |
| `doc/knowledge/INGRESS-PRE-本仓库落地.md` | 新增 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 误把 clf/rewrite 塞进 INGRESS | 本计划非目标写死；I0 先对齐 |
| 双清 cancel / 漏清 | 单测 + 只在 prepare 清一次 |
| 过度设计限流 | MVP 不实现，注释扩展点即可 |

回滚：manus 恢复直接 `clear_cancel`；删除 `ingress.py`。

---

## 7. 验收清单

- [x] `prepare_ingress` + Context  
- [x] run/stream 开跑经管道；`clear_cancel` 收口  
- [x] 图拓扑未改（仍有独立 rewrite/clf 节点）  
- [x] 单测 + 短知识文  
- [x] **未**做 STITCH 服务端 / 限流实现 / 合并超级节点  

---

## 8. 与「把 rewrite/clf 也集成进预处理」的关系（回答设计疑问）

当前 **rewrite、plan_clf 已在图内串行**，彼此通过 state 耦合弱、边界清晰，SSE 可分节点观测——这是优点，不是缺陷。

| 做法 | 建议 |
|------|------|
| **图外 INGRESS**（T2） | 做：开跑准备、取消旗标、日后鉴权/限流 |
| **图内保持 rewrite → clf** | 保持：要 state、要 SSE 卡片、可能调 LLM |
| **合成一个「入口超级节点」** | **不推荐**现做：省不了几条边，却糊掉可观测与单测 |
| **日后图内 subgraph「intake」** | 可选整理手段，**≠** 挪到图外 INGRESS |

因此：**需要「预处理模块」——但是图外门卫；不要为了简化图而把 clf/rewrite 塞进去。**

---

## 9. 等待确认

请确认后我再开始编码。建议口令见 §3。
