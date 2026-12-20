# REASON-TASK：按任务类型定制 reason

> **状态：** **T0～T3 收口**（2026-12-16）  
> **计划：** [`../development/plans/2026-12-16-REASON-TASK-按任务类型定制reason.md`](../development/plans/2026-12-16-REASON-TASK-按任务类型定制reason.md)  
> **代码：** `app/reason_task/`；图节点 `task_clf`；`make_reason_node` / `make_tools_node`

---

## 1. 解决什么

开跑时先判定任务类型，**同一个** `reason ⇄ tools` 环按类型换：

1. **prompt 策略**（T1）：本轮多一块 `[reason_policy]`  
2. **工具权限**（T2）：预写白名单，问答/调研默认点不到写盘

不拆 `reason_qa` / `reason_code` 多节点。`plan_clf` 仍只回答「要不要出计划」，与任务类型正交。

对标大厂：Cursor Ask / Agent 等是「模式换权限 + 换指令」；本仓用 `task_type` 在同一环上落地 MVP。

---

## 2. 图位置

```text
START → query_rewrite → task_clf → plan_clf → (plan →)? reason ⇄ tools …
```

| 节点 / 层 | 做什么 |
|-----------|--------|
| `task_clf` | 读 rewrite 后文本，写 `task_type` / `task_type_reason` / `task_type_source` |
| `reason` | 注入 policy；按类型过滤后再 `bind_tools` |
| `tools` | 模型若仍点了不在名单的工具 → 不执行，回喂 `error:` |

SSE：`task_clf` 更新里可见 `task_type` 三字段。短记忆换轮会把 `task_type` 重置为 `general`。

---

## 3. 四种类型（T0）

| `task_type` | 含义 | 规则直觉 |
|-------------|------|----------|
| **qa** | 问答 / 解释 / 寒暄 | 什么是、请解释、如何实现（无落地词） |
| **edit** | 改码 / 写文件 / 落地实现 | 修复、请实现、write_file |
| **explore** | 只读摸底 | 看看目录、找出用法、grep |
| **general** | 无强信号兜底 | 非法类型也回落这里 |

分类：**仅规则**，不调 LLM。源码：`classify_task_type`。

---

## 4. Prompt 策略（T1）

`build_reason_policy_prompt` 按类型拼短文案，塞进 reason 的 `next_prompt`。  
开关：`REASON_TASK_POLICY_ENABLED`（默认 true；false 不注入）。

| 类型 | 策略要点 |
|------|----------|
| qa | 能直接答就答；非必要不写盘 |
| edit | 先读/检索再改；小改 `str_replace`、新文件 `write_file` |
| explore | 少改文件、多读；汇报后 `terminate` |
| general | 用现有工具推进；最小动作 |

---

## 5. 工具白名单（T2）

规则是**预写对照表**，不是每轮再让模型选工具集。  
开关：`REASON_TASK_TOOL_FILTER_ENABLED`（默认 true；false 全量，仍受 HITL）。

两层：

1. **bind**：reason 只把白名单工具交给模型  
2. **闸**：`tools` 拦截越权调用，日志 `reason_task_tool_blocked=…`

HITL / 路径沙箱仍优先。

### MCP 关闭（默认，含本地 `add` / `echo`）

| 策略 | 可用工具 |
|------|----------|
| **qa / explore** | `terminate`、`workspace_info`、`list_dir`、`read_file`、`grep`、`semantic_search`、`explore_codebase`、`add`、`echo` |
| **edit / general** | 上表全部，再加 `write_file`、`str_replace`、`run_shell` |

### MCP 开启

本地 `add` / `echo` 换成 MCP：

| 策略 | MCP 工具 |
|------|----------|
| **qa / explore** | `mcp_list_tools`、`mcp_tool_schema` |
| **edit / general** | 再加 `mcp_call`、`mcp_call_many` |

qa / explore 默认点不到：`write_file`、`str_replace`、`run_shell`、`mcp_call`、`mcp_call_many`。未知名工具在这两档也拒绝。

---

## 6. 和邻近能力的边界

| 能力 | 关系 |
|------|------|
| **QUERY-REWRITE** | 先整理提问，再给 `task_clf` |
| **PLAN-CLF** | 管要不要 plan，不管 qa/edit |
| **HITL** | 写盘/shell 许可闸；白名单更窄时白名单先挡住 |
| **ARCH-HUB** | 本刀不做多 Agent 调度 |

---

## 7. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_reason_task_clf.py tests/test_reason_task_prompt.py tests/test_reason_task_tools.py tests/test_plan_clf_c1.py tests/test_plan_clf_c2.py tests/test_plan_clf_c3.py -q
```
