# CRED-SCORE：证据可信度分层（检索优先 MVP）

> 前置学习：[`../../knowledge/CRED-SCORE-学习提纲.md`](../../knowledge/CRED-SCORE-学习提纲.md)（LEARN-CRED）  
> 关联记忆：[`../../knowledge/MEM-LAYERS-三类记忆.md`](../../knowledge/MEM-LAYERS-三类记忆.md) · MEM-FACADES  
> 用户已对齐口径（2026-12-07）：CRED ≠ HITL ≠ VERIFY ≠ suppress；MVP **主要打外部检索命中**；主时机在工具返回后，第二时机在喂模型前。

---

## 1. 背景与目标

### 要解决什么

Agent 会把**搜索 / 向量库 / 外部信源**拿回来的材料当硬事实用；其中有的来源不可靠或内容错误。若全部同等信任，后续推理、改文件、回答会跟着错。

**CRED-SCORE** 要做的是：给「外来证据」打上**可信度分层**，让模型近窗与路由知道「谁更硬、谁只能当弱提示」，而不是再搞一套「看得见/看不见」名单（那是 `suppress` / `committed`）。

### 目标（白话）

1. 对**检索类工具返回的命中**（及同类外部证据）给出 `high` / `medium` / `low`（或等价枚举）。  
2. **主时机**：工具刚返回后立刻打分，写入本轮可携带的结构（供后续节点读）。  
3. **第二时机**：`reason` 组装近窗前，按分数对检索证据做**降权展示**（例如标注来源可信度、低分弱提示），不替代 `SessionMemory.surface_messages`。  
4. 分数**主要服务模型 + 路由**；UI / 日志可选、非本刀重点。

### 非目标（本计划明确不做）

- 不替代 HITL（许可）与 VERIFY（步骤验收）。  
- 不给整轮对话、rolling_summary、Explore 报告打 CRED（用户 MVP 排除）。  
- 不对已 `suppress` 的取消轮打分。  
- 不用 LLM 给每条消息打 0～100 花哨分；优先**规则 / 来源启发式**。  
- 不新建向量库 / LONG-MEM；不改会话晋升语义。  
- 不把 `plan_clf` / rewrite 的 `confidence` 与 CRED 混成同一字段。

---

## 2. 现状

| 能力 | 已有 | 缺口 |
|------|------|------|
| 会话表面 | `SessionMemory.surface_messages` / `filter_surface_messages` | 只做可见性，无证据权重 |
| 检索 | `semantic_search` / hybrid / BM25（`app/search/`） | 命中无统一「来源可信度」 |
| 验证环 | `EvalResult`（passed / evidence） | 管步骤对错，不管检索材料信源权重 |
| 分类置信 | rewrite / plan_clf 的 `confidence` | 「判断任务是否清晰」，≠ 证据真伪 |
| Explore | 只读子代理报告 | 本刀不纳入 CRED |
| 记忆门面 | ShortTerm / Session / RunLog | 尚无「证据分」挂载点 |

---

## 3. 设计要点（实现前钉死）

### 3.1 打分对象（MVP）

| 打 | 不打（本刀） |
|----|----------------|
| 检索工具返回的命中条目（路径、snippet、来源标签若有） | 整轮 messages、摘要、Explore 全文 |
| 明确「外部抓取 / 网页类」工具结果（若后续有） | 沙箱内确定性 tool（如本机 `read_file` 成功读到的内容）默认可信，不打 CRED |
| | 已 suppress 的取消轮 |

### 3.2 分层枚举（建议）

| 级别 | 含义（白话） | 示例启发 |
|------|--------------|----------|
| `high` | 可当主证据 | 工作区内已索引源文件命中、权威域名白名单（若配置） |
| `medium` | 可用但需交叉验证 | 普通仓库文件命中但相关度一般 |
| `low` | 仅弱提示，勿单独定案 | 用户帖 / 不明来源 / 相关度极低 |

规则优先；缺信号时默认 `medium`（保守：不误升为 `high`）。

### 3.3 流水线关系（再修订：统一评估入口 + reason 极薄）

**核心思路（用户对齐）：**  
- 做一个**完整的可信评估入口**（任意工具结果都可走同一 API），在 **tools 后处理**一次打完、写进 ToolMessage / `evidence_creds`。  
- **尽量少改、少复杂化 reason**：reason 只做「surface → 已有投影构建」；CRED 展示优先在 C2 已写入消息正文，C3 最多一行委托给投影辅助，不在 reason 里堆策略表。

```text
ToolNode.invoke
  → tools 后处理：对每条 ToolMessage 调
       evaluate_tool_evidence(tool_name, content, ...)   ← 统一入口
         内部：策略表 trust|score_retrieval|skip（实现细节，对外不散落）
         → 改写 content / 追加 evidence_creds
  → …
  → SessionMemory.surface_messages
  → build_model_context（消息上已有 [cred=…] 时模型直接可见）
  → 模型
```

口诀：**证据入口统一评估；reason 不背 CRED 策略。**

### 3.4 「按工具名分流」是不是好方案？大厂怎么做？

| 说法 | 结论 |
|------|------|
| **对外** | 一个函数管所有工具结果 → ✅ 这是要的「完整可信评估」 |
| **对内** | 用工具名（或工具类别）查策略 → ✅ 正常且可维护；不是「每个工具改一遍 reason」 |
| **大厂常见** | 在 **tool/observation 摄入层**（相当于我们的 tools 后处理）给 observation 打标签/置信度/来源；下游 prompt 组装**只读标签**。很少在「思考节点」里再维护一套工具分策。策略表、规则、以后 CRED-LLM 都挂在评估模块，不挂在 reason。 |

因此：**按工具名分流 = 统一函数内部的实现细节**，不是让业务到处 `if tool == ...`。  
比「每个工具文件里各自打分」更易统一管理；比「reason 里再分流」更符合「核心节点保持简单」。

### 3.5 C1 二次开发（统一评估壳）

在 C1 命中打分之上，补完整入口（仍属 credibility 模块）：

- `evaluate_tool_evidence(tool_name, content) -> CredApplyResult`  
  - `trust`：原样返回（完全信任）  
  - `score_retrieval`：解析 → `score_retrieval_hits` → 正文嵌入 cred  
  - `skip`：原样（Explore 等）  
  - 默认未知工具：`skip`（避免误伤）  
- 策略表集中配置；以后加网页工具只改表 + 一种解析器，**不动 reason**。
### 3.5 与现有 confidence 分开

| 字段族 | 语义 |
|--------|------|
| rewrite / plan_clf `confidence` | 对「要不要改写 / 要不要 plan」判断的把握 |
| `EvalResult` | 步骤验收是否通过 |
| **CRED** | 外来证据材料的可信度 |

---

## 4. 步骤表

### C0 — 口径收口进知识文（可与编码并行前完成）

| 项 | 内容 |
|----|------|
| **做什么** | 把 LEARN-CRED 结论写入 `CRED-SCORE-学习提纲.md` 过关节 + 短知识段（或独立 `CRED-SCORE-本仓库落地.md` 骨架）。 |
| **工作目标** | **能力：** 后人打开文档就知道 CRED 打谁、何时打、与 HITL/VERIFY/surface 边界。 **概念：** 可见性 ≠ 可信度。 **边界：** 只文档。 **交给：** C1。 |
| **如何测试** | 文档评审：非目标三条 + 流水线一句话存在。 |
| **完成** | ✅ 2026-12-07：[`CRED-SCORE-本仓库落地.md`](../../knowledge/CRED-SCORE-本仓库落地.md) |

### C1 — 打分纯函数 + 单测（无挂图）

| 项 | 内容 |
|----|------|
| **做什么** | 新增如 `app/context/credibility.py`（或 `app/evaluation/cred_score.py`）：`score_retrieval_hits(hits, *, settings) -> list[ScoredHit]`；规则：相关度阈值、路径是否在 workspace、可选来源白/黑名单配置。 |
| **工作目标** | **能力：** 给定检索命中列表，稳定返回带 `cred` 级别的结构。 **概念：** 纯函数、可单测、不调 LLM。 **I/O：** 入参命中 dict/对象；出参含 `cred: high|medium|low` + `reason`。 **边界：** 不写 state、不改工具。 **依赖：** C0 口径。 **交给：** C2。 |
| **如何测试** | `tests/test_cred_score_c1_rules.py`：权威路径/高相关 → high；不明来源或极低相关 → low；默认 medium。 |
| **完成** | ✅ 2026-12-07：`app/context/credibility.py` + `tests/test_cred_score_c1_rules.py` |

### C2 — 统一 `evaluate_tool_evidence` + tools 后处理（再修订）

| 项 | 内容 |
|----|------|
| **做什么** | ① 实现完整入口 `evaluate_tool_evidence`（内含策略表 + 调 C1）。② `make_tools_node` 后处理对每条 ToolMessage **只调这一入口**，写回 content / 可选 `evidence_creds`。③ 工具实现文件尽量不改；解析不够再动 `semantic_search` 返回格式。 |
| **工作目标** | **能力：** 任意工具结果统一走评估；trust 工具零打扰；检索类带 cred。 **概念：** 对外一个函数，对内按工具/类别分策（大厂式 observation 摄入打标）。 **I/O：** `(tool_name, content) -> CredApplyResult(content, scored, policy)`。 **边界：** 策略与解析不进 reason；未知工具 skip。 **依赖：** C1。 **交给：** C3 尽量变「可选/极薄」。 |
| **如何测试** | `tests/test_cred_score_c2_tools_post.py`：统一入口对 semantic_search / read_file / explore 行为正确；后处理接线冒烟。 |
| **完成** | ✅ 2026-12-07：`evaluate_tool_evidence` + `make_tools_node` 后处理 |

### C3 — 投影/提示构建（极薄；优先不复杂化 reason）

| 项 | 内容 |
|----|------|
| **做什么** | **本质：** 管「投影上下文怎么呈现」「（可选）短提示怎么解释 cred」。**优先：** 若 C2 已把 `[cred=…]` 写进 ToolMessage，C3 可只做：① 在 `project`/`build_model_context` 旁路或小函数里保证标记不被摘要掐掉；② 可选一句用法说明放进既有 plan/上下文短块。**避免：** 在 `make_reason_node` 内再维护工具分策或大段 CRED 逻辑。若 C2 已足够模型可见，C3 可收缩为文档验收 + 一行调用。 |
| **工作目标** | **能力：** 模型看见高低可信；reason 保持核心简单。 **概念：** C3 = 上下文/提示构建层，不是第二套评估器。 **边界：** 不在 reason 重复打分。 **依赖：** C2 把分打进消息。 **交给：** C4。 |
| **如何测试** | 有 cred 的 ToolMessage 经 surface+project 后标记仍在；reason 无新增分策分支（代码评审）。 |
| **完成** | ✅ 2026-12-07：`format_cred_usage_hint` 一行接入 reason next_prompt |

### C4 — 文档 / 待办 / 可选路由钩子收口

| 项 | 内容 |
|----|------|
| **做什么** | 知识文定稿；待办 CRED-SCORE ✅；可选：低分命中占主导时 `step_logs` 记一条「建议再搜/交叉验证」（不做复杂 replan 自动触发，除非你确认加）。 |
| **工作目标** | **能力：** 可维护、可讲清。 **边界：** 路由自动化保持最小。 |
| **如何测试** | `pytest tests/test_cred_score_*.py`；回归 `test_mem_facades_*` / 检索相关旧测不红。 |
| **完成** | ✅ 2026-12-07（本刀不做自动 replan 钩子） |

---

## 5. 涉及文件（预计，按修订）

| 路径 | 变更 |
|------|------|
| `app/context/credibility.py` | C1 已有；C2 增补工具分策 + `apply_cred_after_tool` / 解析检索文本 |
| `app/graph/nodes.py` | **C2：** `make_tools_node` 后处理；**C3：** `make_reason_node` 近窗标注 |
| `app/config.py` / `.env.example` | `CRED_SCORE_ENABLED`、阈值、可选白/黑名单 |
| `app/tools/search_tools.py` | 仅当后处理解析不够时小改返回格式（非首选） |
| `app/graph/state.py` | 可选 `evidence_creds` |
| `app/prompts.py` | C3 **可选**一句用法说明；非主改点 |
| `doc/knowledge/CRED-SCORE-*.md` | 同步分策与挂点 |
| `tests/test_cred_score_c2_*.py` / `c3_*.py` | 新建 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 误标 high → 迷信坏证据 | 默认宁 medium；升 high 条件写死且可测 |
| 误标 low → 不敢用真证据 | 低分只标注/降权，不从 surface 删除 |
| 与 rewrite `confidence` 混用 | 字段名 `cred` / `evidence_cred`，文档写清 |
| 干扰检索回归 | 开关默认 true 但行为为「附加字段」；可一键关标注 |
| 回滚 | 关 `CRED_SCORE_ENABLED`；或 reason 跳过 C3 标注 |

---

## 7. 验收清单

- [x] 文档写清：CRED ≠ HITL ≠ VERIFY ≠ suppress；与 surface 流水线一句话（C0）  
- [x] 检索命中可规则打出 high/medium/low + reason（C1）  
- [x] 工具返回后主打分可见（C2 统一入口 + tools 后处理）  
- [x] reason 极薄用法提示；标记进 ToolMessage，不删消息（C3）  
- [x] 不打整轮 / 摘要 / Explore / suppress 轮  
- [x] 相关单测绿；记忆门面旧测不回归  

---

## 8. 建议切片口令

1. `同意 CRED-SCORE 计划；先做 C0`（只文档）  
2. `继续 C1` → `继续 C2` → `继续 C3` → `收口 C4`  
3. 或：`直接完成到 C4`（当轮授权连做）

---

## 9. 等待确认

**再修订（2026-12-07）：**  
- C2 = **统一** `evaluate_tool_evidence`（内部分策）+ tools 后处理；大厂对齐「observation 摄入打标」。  
- C3 = 投影/提示构建极薄；**reason 不背 CRED 策略**，尽量不复杂化。  
C0～C1 已完成。  
**请确认后说 `继续 C2` 再编码。**
