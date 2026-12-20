# MULTI-AGENT-ROUTE：多模型分级调用（Cursor Router 第一步的人工版）

> 12-20 按用户设计重写：**难度由规则事先标好（高/中/低）→ 统一调用器按档位调模型**；不做关键词自动猜。

## 工作目标

- **做完后**：每次运行开始时确定一个**任务难度档位**（`low` / `mid` / `high`），按档位映射表选模型（默认 `low→local`、`mid/high→cloud`）；图里每个节点按「节点档位表」取模型——`reason` / `plan` / `replan` 跟随任务档位，`query_rewrite` / `plan_clf` / `summarize` / `persist_run` / Explore 子 agent 固定 `low`（本地）。
- **统一统计**：所有模型调用经同一出口，每次调用记录 `节点 / 档位 / profile / 耗时 / 输入（含缓存）/ 输出（含思考）/ 花费`，评测报告按档位汇总。
- **失败升级**：`low` 档（本地）跑完未通过（超步数或自检失败）时，可配置自动升级到 `cloud` 重跑一次。
- **本刀边界**：难度来源只做两种——评测题 `task.json` 的 `difficulty`（easy→low / medium→mid / hard→high）和调用方显式传参；不做模型自动判难度（留作以后用积累的数据训练，对应 Cursor 的 Compass）；同一次运行中途不换模型（避免缓存失效与上下文断裂）。

## 步骤表

| 步 | 做什么 | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** 档位表 + 调用统计器 | 新增 `app/routing/tiers.py`：`Tier = low/mid/high`、`TIER_TO_PROFILE` 映射（可由配置 `LLM_TIER_LOW/MID/HIGH` 覆盖）、`NODE_TIERS` 节点档位表（`"task"`=跟随任务档位）、`parse_difficulty()`（easy/medium/hard 与 low/mid/high 互通）。新增 `app/routing/stats.py`：`CallRecord` + `CallStatsHandler`（LangChain callback，`on_llm_start/on_llm_end` 记耗时与 usage）。 | 难度怎么映射到模型一目了然；统计不改节点代码也能覆盖所有调用（含 bind_tools、流式）。 | `pytest tests/test_routing_tiers.py`：映射、节点档位解析、未知档位报错；用假 LLMResult 验证 handler 记录 token/耗时/花费。 |
| **T1** 路由调用器 | 新增 `app/routing/invoker.py`：`TierInvoker(task_tier, settings)`，提供 `model_for_node(node)`（返回带统计 callback 的 `ChatOpenAI`，同 profile 复用一个实例）和 `invoke(messages, tier, node=...)`；`app/llm.py` 的 `build_chat_model` 增加 `callbacks` 参数。 | 「输入 prompt + 难度 → 调对应模型」的统一入口，同时满足 reason 需要绑工具 / 流式的用法。 | 单测：`task_tier=low` 时 reason 拿到 local、`mid` 时拿到 cloud；summarize 恒为 local；同 profile 只建一个客户端；调用后 `invoker.records` 有记录。 |
| **T2** 接入图与入口 | `app/graph/build.py`：`build_manus_graph(model, ..., invoker=None)`，传了 invoker 时各节点用 `invoker.model_for_node("reason")` 等；`app/manus.py` 的 `run_manus` 增加 `difficulty` 参数（不传则用配置 `LLM_DEFAULT_TIER`，开关 `LLM_ROUTING_ENABLED=false` 时完全走旧逻辑）；`app/tools/explore_tools.py` 改用 low 档；结果里返回 `route_tier` 与 `call_records` 汇总。 | 真正按任务档位分流，节点各取所需。 | 单测（假模型）：开关关闭行为不变；开启后 low 任务所有节点只调 local；mid 任务 reason 调 cloud、summarize 调 local。 |
| **T3** 失败升级 + 评测对照 | `run_manus` 或评测层：low 档运行 `budget_exceeded` / 自检未过时，新工作区用 `mid` 重跑一次（最多 1 次，记录 `escalated=true`）；`evals/eng/runner.py` 把 `task.difficulty` 传给 `run_manus`，`report.py` 按档位汇总通过率与花费；跑「全云端 vs 分级路由」对照。 | 用数据看「通过率不降、云端花费下降多少」。 | 单测：升级只触发一次；真模型对照（需先 `ensure_env` 开本地 vLLM + 云端有额度），报告落 `doc/records/`。 |

请确认后我再开始编码（建议逐步点名，如「完成 MULTI-AGENT-ROUTE T0」）。

## 进度

- **T0 ✅（2026-12-20）**：`app/routing/tiers.py`（`parse_difficulty` / `tier_to_profile` / `NODE_TIERS` / `resolve_node_profile`）+ `app/routing/stats.py`（`CallRecord` / `CallStatsHandler` / `summarize_records`）；价格表迁到 `app/pricing.py`（`evals/eng/pricing.py` 转出）；配置 `LLM_TIER_LOW/MID/HIGH`。`tests/test_routing_tiers.py` 16 项通过；全量离线仅 bge 环境用例失败（与改动前一致）。
- **T1 ✅（2026-12-20）**：`app/routing/invoker.py` `TierInvoker`——按用户要求入口为 **`invoke(messages, tier, node)`**（prompt + 任务难度 + 当前节点名）；另有 `route(tier, node)` 只决策、`model_for(tier, node)` 取模型供 `bind_tools`/流式；模型按「节点 + 实际档位」缓存（与原计划「按 profile 复用」不同：每个节点要挂自己的统计回调）；`build_chat_model` 加 `callbacks`。`tests/test_routing_invoker.py` 7 项通过。
- **T2 ✅（2026-12-20）**：`build_manus_graph(model, ..., route=)` 各节点 `route.model_for(节点名)`；`run_manus(difficulty=, route_invoker=)`，开关 `LLM_ROUTING_ENABLED`（默认 false）/ 默认难度 `LLM_DEFAULT_TIER=mid`，显式传 `model` 时不路由；结果附 `route_tier` / `call_records` / `call_stats`；`app/routing/context.py` 用 contextvar 让 Explore 子 agent 取 `explore`（low）模型；规则快路径登记为 `long_mem_rules`（low）；`build_chat_model` 挂 callbacks 时开 `stream_usage`。`tests/test_routing_graph.py` 8 项通过。**未接**：SSE 入口 `iter_manus_events` / HITL 续跑仍走单模型。
- **T3 ✅（2026-12-20）**：评测层 `run_task(route=, escalate=)` 传题目难度、low 失败新工作区升 mid 一次；`is_quota_error`（403/401/额度耗尽）归 infra 并中止评测；报告「分级路由」小节按档位汇总；`run_eng --route / --no-escalate`，开跑前本地 + 云端各真对话探测。`tests/test_eval_route.py` 8 项通过。**真模型 12/12、实计 ¥0.2523；同 8 题对比全云端每次花费 −20%（easy −56%）**，记录 [`../../records/2026-12-20-MULTI-AGENT-ROUTE-T3.md`](../../records/2026-12-20-MULTI-AGENT-ROUTE-T3.md)。
