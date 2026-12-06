# 开发计划：SUBAGENT-EXP（Explore 完备版）

> 状态：✅ **E0～E5 收口完成**  
> 知识文：[`../../knowledge/SUBAGENT-EXP-本仓库落地.md`](../../knowledge/SUBAGENT-EXP-本仓库落地.md)  
> `EXPLORE_PARALLEL_SEARCH` 默认 **false**；`SEARCH_ROUTE_MODE` 默认 **rules**  
> 日安排：[`2026-12-02-今日工作安排.md`](2026-12-02-今日工作安排.md)  
> 对照：[`../../knowledge/Cursor与DeepSeek-Harness上下文工程.md`](../../knowledge/Cursor与DeepSeek-Harness上下文工程.md)

---

## 1. 背景与目标

### 要解决什么

主 Agent 大范围只读摸索时，多轮 `semantic_search` / 读文件会把长命中堆进主 `messages`，挤占投影近窗。  
**Explore** = Agent 内部一个**专门负责大规模探索的小 Agent**（同进程、独立消息上下文），过程不刷主会话，只交回结构化摘要。

### 能力（完备版做完后）

1. **统一搜索门面**：小范围直接检索 vs 大范围走 Explore（规则 + 可选 LLM 路由）  
2. **Explore 子调用**：独立 messages；只读工具集（复用 hybrid/语义、grep/精读等现有能力）  
3. **结构化报告**写回主 state + SSE 可观测  
4. **规则路由 + 可选 LLM 路由**  
5. **假模型单测 + 脚本化验收**  
6. **增强（同轮力争）**：Explore 内多 query **可选并行**；主 Agent 可连续派 Explore（多实例串行即可，真并行标可选）

### 非目标（本计划仍不做）

- CA-8 多窗产品 UI；全网搜索  
- Explore 可写文件 / 跑危险 shell  
- 搜索命中回写向量库  
- 替换或删除现有 `semantic_search` 工具（小范围仍可用）

---

## 2. 现状

| 项 | 现状 |
|----|------|
| 检索 | `app/search/*` + 工具 `semantic_search`（主 Agent 按需调用） |
| 上下文 | checkpoint 存全量；`build_model_context` 投影；CE-3 长结果落盘 |
| Explore | **无**独立小 Agent / 门面路由 |

---

## 3. 概念冻结（学习已到位后仍须写进实现）

| 点 | 约定 |
|----|------|
| Explore 是什么 | 主 Agent 内部的**只读探索小 Agent**（不是 OS 必开新线程） |
| 运行方式 | **同进程同步** `run_explore(...)`；独立 `messages`；报告写回主 state |
| 小 vs 大 | 规则启发（模糊/全仓/多跳）+ 可选 LLM；主模型也可直接调 `explore_codebase` |
| 与向量索引 | 探索**使用**现有索引；命中**不**入库 |
| 与投影/落盘 | 并存：Explore 减主会话探索过程；投影/落盘仍服务主会话 |

**你还只需拍板的实现细节（确认计划时一并回）：**

1. 主图接入：优先 **工具** `explore_codebase`（reason 按需调），还是再加独立图节点？（建议：**先工具**，简单）  
2. Explore 内最大步数默认（建议 **6～8**）  
3. 并行检索：默认关，配置开关打开（建议默认 **false**）

---

## 4. 步骤表（统一一项工作，下午连做）

### E0 — 门面与路由骨架

| | |
|--|--|
| **做什么** | 路径统一在 **`app/search/explore_*`**（Explore 属搜索范畴，不另起 `app/explore/`）：`explore_report.py`（dataclass）、`explore_route.py`（**大/小查询规则** + `route_search`） |
| **工作目标** | **能力：** 给定 goal 能判定 `small|explore`，并有报告结构骨架。 **概念：** 门面/路由仍是 search 包的一部分；≠ 重写向量库、尚不跑小 Agent。 **I/O：** `route_search(text) -> "small"|"explore"`；`ExploreReport{summary, paths, uncertainties, ...}`。 **边界：** 不调模型、不调工具。 **关系：** E1 runner / E2 工具依赖本步。 |
| **如何测试** | `tests/test_explore_e0_route.py`：规则用例 **≥6**（小范围 ≥3、大范围/explore ≥3），覆盖模糊全仓、已知路径、符号名等 |

### E1 — Explore 小 Agent 核心（同进程、独立上下文）

| | |
|--|--|
| **做什么** | `run_explore(goal, model, tools_readonly, max_steps)`：内部 ReAct 或固定「搜→读→再搜→总结」循环；结束后 LLM/规则生成 `ExploreReport` |
| **工作目标** | **能力：** 主会话不出现探索中间 ToolMessage 全文。 **概念：** 小 Agent = 另一套 messages。 **I/O：** 入参 goal；出参 ExploreReport。只读工具白名单（semantic_search、read、grep 类；禁 write/shell/MCP 写）。 **边界：** 默认串行工具步。 **关系：** E2 挂主 Agent。 |
| **如何测试** | 假模型脚本：2～3 步工具后产出含 paths 的 summary；断言主 state 未混入子 messages |

### E2 — 主 Agent 接入 + state/SSE

| | |
|--|--|
| **做什么** | 工具 `explore_codebase`；loader 注册；state `explore_last_report` 等；`manus` SSE 投影；HITL 跳过（只读） |
| **工作目标** | **能力：** 主 reason 可派 Explore，feed/SSE 能看见摘要卡片级字段。 **边界：** 不改 CA-8。 |
| **如何测试** | 节点/工具单测；可选 FE 展示（有字段即可，大改前端非必须） |

### E3 — LLM 路由（可选完备）+ 配置

| | |
|--|--|
| **做什么** | `SEARCH_ROUTE_MODE=rules|llm|hybrid`；hybrid=规则高置信定案否则短 LLM |
| **如何测试** | 假模型 1 条；rules 路径不调 LLM |

### E4 — 并行增强（配置默认关）✅

| | |
|--|--|
| **做什么** | Explore 内对多个子 query 可选 `concurrent` 检索；主 Agent 多 Explore **串行**即可 |
| **如何测试** | 开关 false 行为不变；true 时单测用假慢检索验证仍汇总为一份报告 |
| **完成** | `explore_parallel_search` 默认 false；`_execute_tool_calls` 线程池；`tests/test_explore_e4_parallel.py` 3 passed |

### E5 — 文档收口 ✅

| | |
|--|--|
| **做什么** | `doc/knowledge/SUBAGENT-EXP-本仓库落地.md`；待办/归档；更新日安排勾选 |
| **如何测试** | offline 相关测绿 |
| **完成** | 知识文 + README 索引；待办移出 SUBAGENT-EXP；归档更新；Explore 单测 27 passed |

---

## 5. 涉及文件（预计）

| 路径 | 动作 |
|------|------|
| `app/search/explore_report.py`、`explore_route.py`、（E1+）`explore_runner.py` 等 | 新增 |
| `app/tools/explore_tools.py` 或并入 loader | 新增 `explore_codebase` |
| `app/tools/loader.py` / `app/hitl/policy.py` | 注册；只读免 HITL |
| `app/graph/state.py` / `app/manus.py` | 报告字段 + SSE |
| `app/config.py` / `.env.example` | 路由模式、max_steps、并行开关 |
| `tests/test_explore_e0_route.py` 等 | 新增 |
| `doc/knowledge/SUBAGENT-EXP-本仓库落地.md` | 新增 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| Explore 多耗一轮模型 | max_steps、可关工具；小范围仍走 semantic_search |
| 假模型脚本变脆 | 固定 Scripted 序列；路由单测与 runner 单测分离 |
| 并行竞态 | 默认关；汇总阶段单线程合并 |

回滚：loader 去掉 `explore_codebase`；删除 `app/search/explore_*.py`。

---

## 7. 验收清单

- [x] 统一门面 + 规则路由  
- [x] Explore 同进程独立上下文 + 只读 + 结构化报告  
- [x] 主 Agent 可调用；state/SSE 可见  
- [x] hybrid LLM 路由（或明确配置默认 rules 且代码路径存在）  
- [x] 并行开关存在且默认 false  
- [x] 单测绿 + 知识文（E5）  
- [x] **未**做可写 Explore / 命中入库 / CA-8  

---

## 8. 等待确认

请确认后下午开始编码。建议口令：

`同意 SUBAGENT-EXP 完备计划；接入方式=工具；max_steps=8；并行默认关；从 E0 开始做`
