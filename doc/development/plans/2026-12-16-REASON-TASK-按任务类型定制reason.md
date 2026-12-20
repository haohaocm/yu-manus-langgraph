# REASON-TASK：按任务类型定制 reason

> **状态：** ✅ **T0～T3 已收口**  
> **T3：** 知识短文 [`../../knowledge/REASON-TASK-按任务类型定制reason.md`](../../knowledge/REASON-TASK-按任务类型定制reason.md)；回归 `test_reason_task_*` + `test_plan_clf_*`
> **T0：** `TaskType` + `classify_task_type` + 图节点 `task_clf` 写入 state  
> **T1：** `build_reason_policy_prompt` 接入 `reason`；开关 `REASON_TASK_POLICY_ENABLED`  
> **T2：** 预写工具白名单 + 按类型 `bind_tools` + 越权回喂；开关 `REASON_TASK_TOOL_FILTER_ENABLED`  

> **日期：** 2026-12-16  
> **已对齐口径：** 先分类任务类型 → 注入该类型 prompt（可后加策略）；**保留现有 reason⇄tools 环**；不拆多个 reason 节点  
> **依赖：** PLAN-CLF（简单/复杂）已存在；QUERY-REWRITE 已存在

---

## 工作目标

做完后：开跑时先判定任务类型（问答 / 改码 / 调研等），`reason` 仍是**同一个节点**，但会带上该类型的额外指令（例如问答少乱写盘、改码先读再改）。复杂任务仍可走现有 `plan_clf → plan`。

本刀边界：

- 不拆成 `reason_qa` / `reason_code` 多节点  
- 不做完整 ARCH-HUB / 多 Agent 调度  
- 不改 `plan_clf` 的「要不要出计划」语义（与任务类型正交）  
- 第一刀以 **prompt 策略**为主；工具白名单可放到后一步

---

## 现状（一句）

图：`query_rewrite → task_clf → plan_clf → plan? → reason ⇄ tools`。T0～T2 后：先判 `task_type`，再注入 policy，并按预写表白名单 bind 工具。`plan_clf` 仍只回答「要不要 plan」。

---

## 步骤

### T0 — 任务类型 + 分类器

| 项 | 内容 |
|----|------|
| **做什么** | 定义类型枚举；规则分类（可复用 hybrid 思路）；写入 state；可观测日志 |
| **工作目标** | **能力：** 每条用户任务得到稳定 `task_type`（至少：`qa` 问答、`edit` 改码、`explore` 调研、`general` 兜底）。<br>**输入/输出：** 读 rewrite 后文本 → `{task_type, reason, source}`；SSE/step_logs 可见。<br>**边界：** 本步不改 reason 进模内容；分类失败回落 `general`。<br>**关系：** 给 T1 注入用；与 `plan_clf_need` 并存。 |
| **如何测试** | 单测：闲聊/解释 → `qa`；「实现/修复/写文件」→ `edit`；「看看目录/找出用法」→ `explore`；无强信号 → `general`。`pytest tests/test_reason_task_clf.py -q` |

### T1 — reason 按类型注入 prompt

| 项 | 内容 |
|----|------|
| **做什么** | 各类型一份短 policy 文案；`reason` 拼进本轮 Human/控制块；开关默认开 |
| **工作目标** | **能力：** 同一 reason 环，不同类型看到不同约束（qa：优先直接答、非必要不写盘；edit：先读/检索再改；explore：少改文件多读）。<br>**输入/输出：** state.`task_type` → `policy_for(type)` 文本；写入投影 dump 可核对。<br>**边界：** 仍 `bind_tools` 全量（本步不改工具列表）；不改 summarize。<br>**关系：** 依赖 T0；T2 才考虑工具子集。 |
| **如何测试** | 单测：构造 state `task_type=qa` 时 invoke 消息含 qa policy；`edit` 含 edit policy；开关关闭则无该块。可用假模型或只断言拼装函数。`pytest tests/test_reason_task_prompt.py -q` |

### T2 — 可选：按类型收紧工具

| 项 | 内容 |
|----|------|
| **做什么** | 类型 → 预写工具白名单（qa/explore 默认不暴露写盘 / shell / MCP 调用）；`reason` 按类型 `bind_tools`；`tools` 越权失败回喂 |
| **工作目标** | **能力：** 对齐大厂「模式换权限」；问答更不容易误改仓。<br>**边界：** HITL 黑名单仍优先；开关 `REASON_TASK_TOOL_FILTER_ENABLED`。<br>**关系：** 依赖 T0/T1。 |
| **如何测试** | `pytest tests/test_reason_task_tools.py -q`：qa bind 无写盘；edit 含写盘；qa 越权 write 不落盘。 |

### T3 — 文档与回归

| 项 | 内容 |
|----|------|
| **做什么** | 知识短文；待办/归档；回归现有 plan_clf/reason 单测 |
| **工作目标** | 口径可复述；旧测试不红。知识页见 [`../../knowledge/REASON-TASK-按任务类型定制reason.md`](../../knowledge/REASON-TASK-按任务类型定制reason.md)。 |
| **如何测试** | `pytest tests/test_reason_task_clf.py tests/test_reason_task_prompt.py tests/test_reason_task_tools.py tests/test_plan_clf_c1.py tests/test_plan_clf_c2.py tests/test_plan_clf_c3.py -q` |

---

## 建议顺序

1. 确认本计划  
2. **T0 → T1**（必做）  
3. T2 收紧工具（已完成）  
4. T3 收口（已完成）  

---

请确认后我再开始编码。同意请点名例如：**「同意，先做 T0」** 或 **「同意，做完 T0～T1」**。
