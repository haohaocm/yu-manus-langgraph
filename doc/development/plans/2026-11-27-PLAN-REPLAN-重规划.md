# 开发计划：重规划（整表换计划）

> 状态：✅ **A0～D 完成**（2026-11-27）  




> 术语：replan（重规划）、plan version（计划版本）、blockers（阻塞说明）、硬进度（已有）

---

## 0. 动手前先学什么（学生向）

| # | 概念 | 一句话 | 建议阅读 |
|---|------|--------|----------|
| 1 | **硬进度 vs 重规划** | 硬进度=在**同一张**清单上推进；重规划=旧清单作废或归档，换**一张新**清单并从合适位置再跑 | 知识文「后置」节；`app/plan/progress.py` |
| 2 | **何时触发 replan** | 常见：当前步 `failed`、连续失败、模型/规则判断「清单已过时」；**不是**每次工具失败都立刻整表重来 | 本计划 §0b |
| 3 | **version（版本）** | 每换一版 plan，`version` +1，便于日志/checkpoint 区分「第几版计划」 | 大厂 Plan 树里的 version |
| 4 | **保留什么** | 通常保留：用户目标、已完成事实（在 messages/记忆里）；**新 steps** 由 plan/replan 节点重新生成；cursor 重置 | — |
| 5 | **图上挂在哪** | 常见：`tools` 后条件边 → `replan`（或复用 `plan` 节点）→ 再 `reason`；或 reason 调用「请求重规划」工具（本切片优先**条件边+节点**，更可测） | `app/graph/build.py` |
| 6 | **和评价节点的区别** | 评价=「这一步算不算完成」；重规划=「整张表要不要换」——本步不做评价节点 | 待办验证环 |
| 7 | **LangGraph 条件边** | `add_conditional_edges` 根据 state 选下一节点；重规划要用路由函数读 `plan_status` / 计数器 | `build.py` + LEARN-LG 穿插 |

### 0b. 本切片触发策略（MVP，确认前可改）

| 触发 | 行为 |
|------|------|
| 当前步为 `failed`（tools 推进已写入，含工具失败） | 进入 replan（有上限） |
| 已 replan 次数 ≥ `max_replans`（建议默认 2） | **不再** replan，回 reason 或走向结束/放弃（单测写清） |
| 普通成功推进 | 不进 replan |
| HITL 用户拒绝（后置） | **本切片不做**。落点建议：先跟 **HITL-DYN / 工具失败回喂** 做「拒绝后同一步重试」；若拒绝意味着路径作废，再作为 **重规划的第二触发源** 接到本图的 replan 边（单独一小步，不堵本切片） |

**不做（本切片）：** 模型口头说「我要重规划」就信；HITL 批新计划；评价节点；完备分类器。

### 0c. 对话对齐（学生理解校正）

| 说法 | 校正 |
|------|------|
| 推翻旧进度再规划 | **半对**：换新清单、cursor 重置；**已完成事实与工具结果仍在 messages/记忆里**，不是物理删除历史 |
| 失败/拒就 replan | **工具失败 → failed → replan** 是本切片 MVP；**用户拒绝**先当后置，勿与「同一步重试」混为一谈 |
| 要加 version | ✅ |
| 目标不变 + 完成内容 + 结果都保留 | ✅ 目标与结果靠记忆/消息保留；新清单**参考**旧计划与失败原因生成，不必把已完成步原样抄进新表 |
| replan 当 reason 的「额外节点」且与 reason 互通 | ✅ **独立节点**；MVP 边多为 `tools → replan → reason`；一般不需要 reason⇄replan 双向乱连 |
| 评价与重规划分开 | ✅ 无直接绑定 |

---

## 1. 背景与目标

**要解决：** 硬进度下失败只停在当前步；清单整体错误或路径走不通时，系统无法换一版计划继续。

**做成后系统能怎样：**

- 检测到失败（及次数未超限）→ 进入重规划节点 → 产出新 `plan` / 重置 cursor 与 status → `plan_version` +1 → 回到 reason；  
- 注入块能显示「第 N 版计划」；  
- 假模型单测可断言：失败 → 新清单 → index 归零（或约定语义）。

**非目标：** 验证环、完备 need_plan 分类、UI、无限次 replan。

---

## 2. 现状

| 项 | 行为 |
|----|------|
| 图 | `START → plan? → reason ⇄ tools → summarize`，无 replan 边 |
| 失败 | `advance_after_tools` 标 `failed`，不推进 |
| prompt | 写明 formal replan out of scope |
| 包 | `app/plan/` 已有 Plan / 推进 / 注入 |

---

## 3. 步骤表

### 步骤 A — 学完概念后的状态字段与纯函数 ✅

| 栏 | 内容 |
|----|------|
| **做什么** | 扩展 `Plan` / state：`plan_version`、`replan_count`、可选 `plan_blockers`（短字符串）；提供 `Plan.replan_with_steps(new_steps, *, reason)` → 新对象（version+1、cursor=0、statuses 重建、记录 blocker） |
| **工作目标** | **能力：** 代码能表示「第几版计划、重规划过几次」。**概念：** 换表不是改一行标题，而是新快照。**I/O：** from_state / to_state_updates 含新字段。**边界：** 不调用 LLM。**关系：** 供 B/C。 |
| **如何测试** | pytest：replan_with_steps 后 version、index、statuses 正确 |

### 步骤 B — replan 节点（可复用 plan LLM） ✅

| 栏 | 内容 |
|----|------|
| **做什么** | 新增 `make_replan_node`（或 plan 节点带 mode）：输入用户目标 + 旧 plan + 失败步/blocker → 调模型产出新 steps → `replan_with_steps` 写回 state；`replan_count += 1` |
| **工作目标** | **能力：** 失败后拿到一张新清单。**概念：** 重规划节点不绑工具。**I/O：** 与 plan 类似的 JSON steps。**边界：** 不做 HITL 批计划。**关系：** 挂在 C 的边上。 |
| **如何测试** | 假模型固定返回新 steps；断言 state.plan 与 version |

### 步骤 C — 图路由：tools 后是否进 replan ✅

| 栏 | 内容 |
|----|------|
| **做什么** | `route_after_tools`（或并行路由）增加：`failed` 且 `replan_count < max` → `replan`；否则原逻辑 reason/summarize；replan → reason；配置 `PLAN_MAX_REPLANS` |
| **工作目标** | **能力：** 自动在失败时走重规划。**概念：** 条件边读硬进度状态。**边界：** terminate 成功仍走 summarize，不因 failed 误进。**关系：** 接 B。 |
| **如何测试** | 假模型图：第一步工具失败 → 进入 replan → 新 plan → 再成功；超限不再进 replan |

### 步骤 D — 注入与 prompt + 收尾 ✅

| 栏 | 内容 |
|----|------|
| **做什么** | `format_for_prompt` 增加 version 行；`NEXT_STEP_PROMPT` 改为「运行时可能整表重规划，以最新 Plan 块为准」；单测/知识文/待办归档 |
| **工作目标** | 模型看见版本；文档与硬进度切片衔接。 |
| **如何测试** | 注入含 version；相关 pytest 绿 |

---

## 4. 涉及文件（预计）

| 路径 | 改动 |
|------|------|
| `app/plan/models.py` / 新 `replan.py` | version、replan_with_steps |
| `app/graph/state.py` / `nodes.py` / `build.py` | 字段、节点、路由 |
| `app/config.py` / Settings | `PLAN_MAX_REPLANS` |
| `app/prompts.py` | 去掉 out of scope，改为以最新块为准 |
| `app/manus.py` / checkpointing | 透传新字段 |
| `tests/test_plan_replan.py` | 单测 |
| 知识文 / 待办 / 归档 / records | 收尾 |

---

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 失败就 replan 过于敏感 | 仅 `failed` 触发 + 次数上限 |
| 新计划丢掉已完成事实 | 事实留在 messages；新清单可含「继续…」步骤，不删历史消息 |
| 与 terminate 路由打架 | 路由先判断 terminate/终态再看 failed |
| 回滚 | 去掉 replan 边与节点，恢复 prompt 一句即可 |

---

## 6. 验收清单

- [x] `plan_version` / `replan_count` 可序列化进 state  
- [x] 失败且未超限 → replan → 新清单 + version+1 + cursor 重置  
- [x] 超限不再 replan（行为有单测）  
- [x] 注入显示版本；prompt 与硬进度分工仍清晰  
- [x] 假模型 pytest 全绿；函数中文注释  

---

## 7. 完成说明

本切片已闭环。下一指针建议：评价节点/验证环，或穿插学 LangGraph。
