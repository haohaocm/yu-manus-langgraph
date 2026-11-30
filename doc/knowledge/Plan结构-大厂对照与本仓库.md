# Plan 结构：大厂思路 vs 本仓库

## 大厂常见 Plan 结构（编码 Agent）

成熟系统里的「计划」通常不是一段散文，而是 **可执行的任务状态机**：

```text
Plan
├── goal（用户目标摘要）
├── steps[]（有序步骤）
│     ├── id / title / acceptance（完成标准）
│     ├── status: pending | in_progress | done | failed | skipped
│     └── evidence（可选：关联的工具结果/测试）
├── cursor / current_step_id（当前焦点）
├── blockers / notes
└── version（便于 replan 换一版计划）
```

| 能力 | 含义 |
|------|------|
| **分解** | 复杂任务 → 可观察步骤（读/改/测） |
| **进度** | 当前步硬跟踪，完成则推进 |
| **验收** | 步骤带成功条件（文件存在、测试绿） |
| **失败处理** | 失败不盲进；触发重试或 replan |
| **对模型可见** | 每轮把「清单+当前步+已完成」注入上下文 |

---

## 本仓库已实现

| 字段/行为 | 现状 |
|-----------|------|
| 代码包 | **`app/plan/`**：`models` / `progress` / `replan` / `need` / `parse` / `format_context` |
| 图 | `plan? → reason ⇄ tools`；失败且未超限 → **`replan` → reason**；终态 → summarize |
| `plan` / 硬进度 | 清单 + `plan_step_index` / `plan_status`；工具成功推进，失败标 `failed` |
| `plan_version` / `replan_count` / `plan_blockers` | 重规划换表、版本+1、次数上限 `PLAN_MAX_REPLANS` |
| 注入 | `[done]`/`→`/`[ ]` + **version 行**；`NEXT_STEP`：以最新 Plan 块为准，运行时可能 replan |
| 判定 | 工具成功/评价通过⇒+1；`terminate` 不计步；HITL 连拒≥3→failed→replan（[`HITL-DYN-本仓库落地.md`](HITL-DYN-本仓库落地.md)） |

**已有：清单 + 硬进度 + 整表重规划 + 验证环 + HITL-DYN + PLAN-CLF（hybrid 分流）。** 见 [`PLAN-CLF-本仓库落地.md`](PLAN-CLF-本仓库落地.md)。

---

## 能力白话

| 能力 | 本仓库 |
|------|--------|
| 清单 | ✅ |
| 硬进度 | ✅ |
| 重规划 | ✅（工具失败触发，有上限） |
| 验收 | 轻量=工具成功；硬验收 → 验证环待办 |
| 注入 | ✅ Plan 与会话记忆两路分工 |

---

## 会话记忆 vs Plan

reason 时：Plan 块管「做到哪 / 第几版」；消息与投影管事实与历史，不得覆盖 cursor。重规划换清单，**不删** messages。

---

## 后置

| 能力 | 说明 |
|------|------|
| 评价节点 / 验证环 | 不单靠工具成功判定步完成 |
| 完备是否规划分类 | ✅ PLAN-CLF hybrid（structured 已淘汰） |
| HITL 拒绝 → replan | 可选第二触发源 |

计划：硬进度 [`../development/plans/2026-11-27-PLAN-PROG-硬进度跟踪.md`](../development/plans/2026-11-27-PLAN-PROG-硬进度跟踪.md)；重规划 [`../development/plans/2026-11-27-PLAN-REPLAN-重规划.md`](../development/plans/2026-11-27-PLAN-REPLAN-重规划.md)
