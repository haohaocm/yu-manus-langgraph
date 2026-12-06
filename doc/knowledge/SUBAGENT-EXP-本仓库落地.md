# SUBAGENT-EXP：本仓库落地（Explore 只读探索小 Agent）

> 状态：**E0～E5 收口**（2026-12-02）  
> 计划：[`../development/plans/2026-12-02-SUBAGENT-EXP-Explore完备版.md`](../development/plans/2026-12-02-SUBAGENT-EXP-Explore完备版.md)  
> 对照：[`Cursor与DeepSeek-Harness上下文工程.md`](Cursor与DeepSeek-Harness上下文工程.md)

---

## 1. 解决什么

主 Agent 大范围摸仓时，多轮 `semantic_search` / `read_file` 会把长命中堆进主 `messages`，挤占投影近窗。  

**Explore** = 主 Agent **内部**的只读探索小 Agent：同进程同步调用、独立 messages、只用只读工具，结束后交回结构化 `ExploreReport`，过程不刷主会话。

**不是：** 新 OS 进程 / 多窗产品 UI（CA-8）/ 可写子代理 / 命中回写向量库 / 全网搜索。

---

## 2. 能力一览

| 能力 | 说明 |
|------|------|
| 报告结构 | `ExploreReport{summary, paths, uncertainties, notes}` |
| 小 Agent | `run_explore(goal, model)`：ReAct + 结束时 JSON 总结 |
| 只读工具 | 仅 `read_file` + `semantic_search`（白名单校验） |
| 主接入 | 工具 `explore_codebase`（reason 按需调） |
| 路由 | `route_search` → `small` \| `explore`；模式 `rules`（默认）/ `llm` / `hybrid` |
| 并行 | 同轮多 `tool_calls` 可选线程池并行；**默认关** |
| 可观测 | state `explore_last_report`；SSE 投影 `explore_summary` / `explore_paths` / … |
| HITL | `explore_codebase` 只读 → `allow_auto` |

---

## 3. 调用链

```text
主 reason
  → tool: explore_codebase(goal)
       → route_search(goal)          # SEARCH_ROUTE_MODE
       → [small] 跳过 Explore，提示改用 semantic_search / read_file
       → [explore] run_explore(...)  # 独立 messages；只读工具
            → ExploreReport
       → ToolMessage（摘要 + EXPLORE_REPORT_JSON）
  → tools 节点解析 → state.explore_last_report
  → manus SSE 投影摘要字段
```

- 小范围任务仍走主会话的 `semantic_search` / `read_file`；**不删除**现有检索工具。  
- 主 Agent 连续多次 Explore：**串行**即可（本计划不做多实例真并行）。

---

## 4. 配置

| 环境变量 | 默认 | 含义 |
|----------|------|------|
| `SEARCH_ROUTE_MODE` | `rules` | `rules` / `llm` / `hybrid` |
| `EXPLORE_MAX_STEPS` | `8` | Explore 内最大工具轮次 |
| `EXPLORE_PARALLEL_SEARCH` | `false` | 同轮多 tool_calls 是否并行 |

对应 Settings：`search_route_mode`、`explore_max_steps`、`explore_parallel_search`（见 `app/config.py`、`.env.example`）。

---

## 5. 关键路径

| 路径 | 职责 |
|------|------|
| `app/search/explore_report.py` | 报告 dataclass |
| `app/search/explore_route.py` | `route_search` / rules / llm / hybrid |
| `app/search/explore_runner.py` | `run_explore`；可选并行 `_execute_tool_calls` |
| `app/search/explore_tools_readonly.py` | 只读白名单加载与断言 |
| `app/tools/explore_tools.py` | `explore_codebase` |
| `app/tools/loader.py` | 注册工具 |
| `app/hitl/policy.py` / `gate.py` | 只读免审批 |
| `app/graph/state.py` | `explore_last_report` |
| `app/graph/nodes.py` | tools 写回 report |
| `app/manus.py` | SSE 投影 |
| `app/prompts.py` | 何时派 Explore 的提示 |

---

## 6. 路由直觉（rules）

- **small**：已点名路径/符号、单文件阅读、「读一下 / semantic_search …」等。  
- **explore**：全仓/梳理/找出所有/端到端/架构、或软提示「哪些地方 / 相关文件」等。  
- **hybrid**：规则 **high** 置信直接定案；**low** 再短调 LLM；失败回退规则。  
- 主模型也可**直接**调 `explore_codebase`；工具内仍会再跑一次路由（small 则跳过 runner）。

---

## 7. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_explore_e0_route.py `
  tests/test_explore_e1_runner.py `
  tests/test_explore_e2_tool.py `
  tests/test_explore_e3_route.py `
  tests/test_explore_e4_parallel.py -q
```

假模型用 `ScriptedChatModel`；`set_explore_model_override` 可注入，避免打真 LLM。

---

## 8. 明确不做（仍待办/非目标）

- CA-8 多窗产品 UI  
- Explore 可写 / shell / MCP 写  
- 探索命中回写向量库  
- 主会话多 Explore 真并行（仅内部同轮工具可选并行）  
- 替换删除 `semantic_search`
