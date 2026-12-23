# Changelog

> 版本约定（自 1.11.30 起）：**`1.月.日`**（如 `1.12.07`），与日历对齐便于日记式发布。

## 1.12.23 — 2026-12-23

收尾门禁与任务分类修复；流式入口接多模型路由；向量缓存与索引对账；提示词瘦身。12 题工程回归 12/12，reason 输入 token −38.1%、实计花费 −42.4%。

### 新增 / 强化

- **STEP-STOP**：瞬时故障分类按工具名区分，修正业务词 timeout 误判；无测试文件时认可 run_shell 手动验证；新增本地 AI 完成裁判 `completion_judge`（`COMPLETION_JUDGE_ENABLED`，默认关）
- **GATE-TRIGGER**：任务类型改为「规则先判、低置信问本地小模型」混合分类（`TASK_CLF_MODE`）；VERIFY-GATE 在「判成 edit 或本轮成功写过文件」时都检查，分类判错也不漏检
- **ROUTE-SSE**：流式入口 `/agent/stream` 与 HITL 续跑接多模型路由，续跑沿用首跑档位；各入口可透传 `difficulty`
- **EMB-CACHE**：Postgres（pgvector，复用 `VEC_DB_URL`）`embed_cache` 向量内容哈希缓存 + 延迟清理（`EMB_CACHE_*`）；真 bge 温缓存建索引 17.07s → 0.09s
- **IDX-RECONCILE**：检索前文件指纹对账，shell / IDE / git 等外部增删改自动增量同步（`SEARCH_RECONCILE_ENABLED`）
- **PROMPT-SLIM**：`NEXT_STEP_PROMPT` 改为按需拼装精简块（`PROMPT_SLIM_ENABLED`，可一键回退）
- **SEARCH-CORPUS-CAP**：索引默认排除评测产物目录，忽略列表支持 `*` 通配，块上限 8000 → 20000

### 说明

- 发布说明：[`doc/records/2026-12-23-1.12.23-发布说明.md`](doc/records/2026-12-23-1.12.23-发布说明.md)
- 当日安排：[`doc/development/plans/2026-12-23-今日工作安排.md`](doc/development/plans/2026-12-23-今日工作安排.md)

## 1.12.20 — 2026-12-20

多模型分级路由（本地 + 百炼 qwen + DeepSeek）；规则难度分类器；工程回归集与工具调用加固；Java 网关对接；长期记忆增强。

### 新增 / 强化

- **MULTI-AGENT-ROUTE**：难度档位表 + 节点档位表 + `TierInvoker` 路由调用器 + 每次调用统计（耗时 / token / 花费）；`run_manus(difficulty=)`，开关 `LLM_ROUTING_ENABLED`（默认关）；评测 low 失败升 mid、403 额度中止；真模型 12/12
- **DIFF-CLF**：规则难度分类器 `app/routing/difficulty.py`，不传难度时自动判档并输出理由；12 题一致率 12/12
- **DEEPSEEK-MODEL / CLOUD-MODEL / CLOUD-QWEN**：`LLM_PROFILE=cloud|local|deepseek|deepseek_pro`；百炼 qwen4-35b-a3b（流式思考 + Responses API）；DeepSeek `thinking.type`；`app/pricing.py` 分时单价与花费估算
- **EVAL-ENG / TOOLCALL-ROBUST / VERIFY-GATE**：12 题工程回归集；漏出 tool_call 兜底、写 `.py` 语法守卫、覆盖删定义拒写；edit 收尾证据门禁
- **REASON-TASK / FS-SCOPE / SUMMARIZE-TURN-SCOPE**：按任务类型定制推理与工具白名单；读可出工作根、敏感路径硬拒；总结只看本轮
- **INT-1**：Java 网关同步 + SSE 转发、502/504 错误码、可选 `INGRESS_API_KEY`
- **LONG-MEM**：中途记规则、子目录 `agent.md`、去重与冲突审计、只读合并 `AGENTS.md` / `CLAUDE.md`
- **FE**：文件树类型图标、运行中可打草稿、`(pending)` 线程修复
- **CTX-8K**：上下文估算 / 裁剪代码保留，默认关闭

### 说明

- 发布说明：[`doc/records/2026-12-20-今日收工与发布说明.md`](doc/records/2026-12-20-今日收工与发布说明.md)
- 明日安排：[`doc/development/plans/2026-12-21-今日工作安排.md`](doc/development/plans/2026-12-21-今日工作安排.md)

## 1.12.14 — 2026-12-14

外置向量库可选；工作区绝对路径问答；跨会话长期记忆 P0。

### 新增 / 强化

- **VEC-DB**：PostgreSQL + pgvector（`manus_vec`）；`PgVectorStore`；hybrid 可选读/写；增量 path；默认仍 json
- **WS-PATH-FIX**：`workspace_info` + 提示纠偏 + reason `[workspace]` 注入
- **LONG-MEM P0**：`agent.md` / `preferences.md`；cache + 进模；开跑记规则；结束更新偏好
- **实战 / 文档**：AUTO-INDEX、TOK-1 宽预算、VEC dogfood、LONG-MEM/WS-PATH 烟测 records；完成情况 v1.12.14

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.14.md`](doc/development/平台完成情况-v1.12.14.md)
- 收工说明：[`doc/records/2026-12-14-今日收工与发布说明.md`](doc/records/2026-12-14-今日收工与发布说明.md)
- 明日安排：[`doc/development/plans/2026-12-15-明日工作安排.md`](doc/development/plans/2026-12-15-明日工作安排.md)

## 1.12.10 — 2026-12-13

检索结构切块与类型分流；进模 token 硬帽；IDE 一键 shell；写项目自测收口。

### 新增 / 强化

- **CHUNK-AST / CHUNK-ROUTE**：`chunk_python_ast`；`SEARCH_CHUNK_MODE=line|ast|auto`；Markdown H1～H3 切块
- **TOK-1 / TOK-1-SUM**：`token_budget`；reason + summarize 进模裁剪（默认预算 0）
- **FE-CHAT-B4b**：`POST /workspace/shell` + 对话壳底栏
- **自测 / 文档**：RealWorld、Agent-RW、烟测 records；完成情况 v1.12.10；明日安排 12-14

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.10.md`](doc/development/平台完成情况-v1.12.10.md)
- 明日菜单：[`doc/development/plans/2026-12-14-今日工作安排.md`](doc/development/plans/2026-12-14-今日工作安排.md)

## 1.12.9 — 2026-12-09

对话壳成为主入口（DSH 布局）；工作根 shell 信任；算法/MCP dogfood 文档收口。

### 新增 / 强化

- **FE-CHAT-A / FE-STATIC**：`app/static/chat/`；`/` 对话壳；`/stream`、`/legacy-run` 兼容；`main.py` 去内嵌 HTML
- **FE-DSH-UI**：用户右气泡、AI 左正文、思考小字、完成后自动折叠、浅色大 Composer
- **HITL-SHELL-TRUST**：`HITL_TRUST_WORKSPACE_SHELL`（根内 cwd 免批 / 出逃要批 / 黑名单硬拒）
- **文档**：[`对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md)；完成情况 v1.12.9
- **实战记录**：DOGFOOD-ALGO two_sum；LIVE-MCP 烟测与多题中止记录

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.9.md`](doc/development/平台完成情况-v1.12.9.md)
- 前端指南：[`doc/knowledge/对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md)
- 下一意向：**FE-CHAT-B**（IDE 壳）/ ALGO-MEDIUM / LEARN-CODELOOP

## 1.12.8 — 2026-12-08

写项目能力加固：路径感知并行、写后增量索引、工作区文档；算法评测目录；晚间联调（shell HITL 仍为自动跑测卡点）。

### 新增 / 强化

- **工具路径感知并行**：`tool_batch_scheduler` 切批 + `path_lock` 读写锁；`TOOL_BATCH_PATH_AWARE` / `TOOL_PATH_LOCK`
- **IDX-INC**：`incremental.py` 脏路径 + `refresh_hybrid_for_paths`；写工具打标、搜入口懒刷新；`SEARCH_INCREMENTAL`
- **HITL 写信任**：根内 `write_file`/`str_replace` 免批（`HITL_TRUST_WORKSPACE_WRITES`）
- **WS-DEV-DOC**：[`用本Agent开发真实项目.md`](doc/knowledge/用本Agent开发真实项目.md)
- **EVAL-CODE**：`evals/algo/` 约 30 题 + `tests/test_algo_catalog.py`
- **联调**：算法「两数之和」写文件+自测（批准 shell 后 completed）；mcp-java 切流旁路验证

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.8.md`](doc/development/平台完成情况-v1.12.8.md)
- 晚间结果：[`doc/records/2026-12-08-晚间联调测试结果.md`](doc/records/2026-12-08-晚间联调测试结果.md)
- 下一意向：**HITL-SHELL-TRUST**（计划已备）/ 全自动算法 dogfood / LIVE-MCP

## 1.12.7 — 2026-12-07

证据可信度 + 工具失败回喂；reason 流程文档。

### 新增 / 强化

- **CRED-SCORE**：规则打分 `credibility.py`；统一 `evaluate_tool_evidence`；tools 后处理标注检索命中 `[cred=…]`；reason 极薄用法提示
- **ERR-1**：`tool_failure_feedback`；`last_tool_errors`；reason 拼 `[tool_failed]`（≠ VERIFY / 瞬时重试）
- **文档**：[`reason节点执行流程.md`](doc/knowledge/reason节点执行流程.md)（整节点 + next_prompt 拼块图）

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.7.md`](doc/development/平台完成情况-v1.12.7.md)
- 本轮日志：[`doc/records/2026-12-07-工作与学习日志.md`](doc/records/2026-12-07-工作与学习日志.md)
- 下一意向：BOX-REC / PRIV-FILTER / CRED-LLM / LONG-MEM

## 1.12.6 — 2026-12-06

自 1.11.30 起：入图管道、取消与 run 身份、Explore、提问整理、结束收尾与三类记忆门面。

### 新增 / 强化

- **QUERY-REWRITE**：`app/rewrite/`（normalize + rules + llm）；图 `START → query_rewrite → plan_clf`；可关；SSE 露出整理字段
- **FE-OPT / FE-STOP / FE-STITCH**：`/stream` 中文可观测卡片、真取消、Enter/Shift+Enter + 500ms 组句
- **SUBAGENT-EXP**：Explore 只读小 Agent；`explore_codebase`；路由 / 并行配置
- **STOP-RUN + INGRESS-PRE + RUN-ID**：图外开跑管道；协作取消；后端发 `run_id`；`/agent/cancel`
- **GRAPH-PHASES**：图内 `persist_run`；过程 EventLog 缓冲，结束统一 flush
- **ATTEMPT-HIST**：取消轮 `suppressed_run_ids`；消息打标；表面历史过滤
- **MEM-LAYERS + MEM-FACADES**：短期 / 会话（`committed_run_ids`）/ 运行日志契约；门面 `ShortTermMemory` / `SessionMemory` / `RunLogMemory` 挂 ingress、persist、reason、manus
- **HITL**：续跑复用原 `run_id`，不误清本轮 EventLog 缓冲

### 说明

- 完成情况：[`doc/development/平台完成情况-v1.12.6.md`](doc/development/平台完成情况-v1.12.6.md)
- 本轮日志：[`doc/records/2026-12-06-工作与学习日志.md`](doc/records/2026-12-06-工作与学习日志.md)
- 下一意向：LONG-MEM / CRED-SCORE / PRIV-FILTER / CA-8（见待办）

## 1.11.30 — 2026-11-30

编排与安全主线加厚；学习笔记收口。

### 新增 / 强化

- **VERIFY-LOOP**：单步评价、瞬时重试、verify_task、可选 llm_judge；`app/evaluation/`
- **HITL-DYN**：MCP/动态风险分级、包装扩展、MCP 提案可读、连拒→replan；`reject_recovery`
- **PLAN-CLF**：`app/classify/` 规则+LLM+hybrid；图节点 `plan_clf`；structured 首轮淘汰
- **LEARN-LG**：`doc/knowledge/LangGraph学习笔记.md`
- 评测 hard 扩展至约 **126** 题；进度总览 / 淘汰备忘 / 当日工作日志

### 说明

- 默认 `PLAN_CLF_MODE=hybrid`；HITL / 验证环开关见 `.env.example`
- 下一优先建议：FE-OPT 或 QUERY-REWRITE（见 `doc/development/plans/2026-12-01-明日工作安排.md`）

## 0.0.1 — 2026-11-26

首个公开打包版本。

### 能力

- LangGraph Manus：Plan（可选）+ reason ⇄ tools + summarize
- 工具：读/写/shell/检索/terminate；默认工作区 `artifacts/agent_workspace`
- SSE：节点事件 + summarize token；`/stream` 续聊 thread
- HITL：写文件/shell 审批（interrupt + resume）
- 评测：`python -m evals.ca7.run_ca7`（离线 + 真模型题）

### 说明

- 需本机隧道 Qwen `18000`、bge `18001` 做真联调
- 产品壳暂用 `/stream`；UI 优化见待办 FE-OPT
