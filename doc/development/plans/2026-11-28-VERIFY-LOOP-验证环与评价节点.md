# 开发计划：验证环与评价节点（VERIFY-LOOP）

> 状态：✅ **完成**（V0～V10，2026-11-30）  
> 术语：acceptance（验收条件）、evaluate（评价）、verify loop（验证环）、工具成功 vs 业务合格  
> 代码：`app/evaluation/`；落地总览 [`../../knowledge/验证环-本仓库落地.md`](../../knowledge/验证环-本仓库落地.md)

---

## 0. 对话结论（约束）

| # | 结论 |
|---|------|
| 1 | 流程合理：**合格才推进**；不合格 **同一步重试**；达上限再 **replan**（已有） |
| 2 | **HITL** 与 **自动校验** 独立：前者管风险许可，后者管结果对不对 |
| 3 | **MVP：评价为 tools 内纯函数**（非独立图节点）；包已平级拆到 `app/evaluation/` |
| 4 | **优先规则/跑测**，少用模型打分；打分仅作后置增强 |
| 5 | 工程按 **多切片** 推进；**须用户当轮点名**才编码 |
| 6 | 效率：按工具类型门控；默认 `PLAN_STEP_MAX_RETRIES=3` |
| 7 | **工具成功 ≠ 业务合格**：参数错、返回错内容 → 不合格 |
| 8 | **规划只出 steps**；评价默认 **按工具类型**（不强迫 plan prompt 产 acceptance） |
| 9 | **瞬时失败 vs 逻辑失败** 分流重试 → **后置 V6b**（见 §3b） |

### 0b. 动手前先学（学生向）

见 [`../../knowledge/验证环与评价节点-学习提纲.md`](../../knowledge/验证环与评价节点-学习提纲.md) + 明日 LEARN-LG（含 AI 数据流）。

---

## 1. 背景与目标

**要解决：** 硬进度用「工具成功」推进过粗；缺少业务合格判定与「不通过→重试→再 replan」闭环。

**做成后：**

- 步可带 acceptance（或按工具类型默认准则）；  
- tools 后进入 evaluate：pass → 推进（或确认推进）；fail → 回 reason 并带失败原因；同一步失败次数达上限 → 走现有 replan；  
- 可选：收工前任务级 verify（如必须 pytest 绿才允许 success terminate）；  
- 假模型单测覆盖主路径。

**非目标（本大项内可标后置子项）：** 完备自动生成一切 acceptance、UI 勾选板、全程 LLM 考官为主。

---

## 2. 现状（2026-11-30）

| 项 | 行为 |
|----|------|
| 单步评价 | `app/evaluation/`：tools 后 `update_plan_after_tools_with_eval` |
| 推进 | 默认 `eval_pass` 才 +1；可切 `tool_success` |
| 失败 | 未满重试 → reason + `[eval_failed]`；满 3 → failed → replan |
| 未做 | 任务级 `verify_task`、瞬时/逻辑分流重试、类型门控、llm_judge |

---

## 3. 步骤表（V0～V5：已完成，供对照学习）

### 步骤 V0 — 概念冻结与字段设计（文档+state 草图）

| 栏 | 内容 |
|----|------|
| **做什么** | 冻结：acceptance 形状（如 `{type, ...}`）、`step_retry_count`、`last_eval`；写清与硬进度/replan 的优先级 |
| **工作目标** | **能力：** 团队（你）对字段与边有单一真相。**概念：** 工具成功≠业务合格。**I/O：** 设计表。**边界：** 不写图逻辑。**关系：** 后续都依赖。 |
| **如何测试** | 文档评审；对照提纲 §7 |

### 步骤 V1 — 规则评价纯函数（无 LLM）

| 栏 | 内容 |
|----|------|
| **做什么** | `app/plan/evaluate.py`：`evaluate_step(plan, messages, acceptance) -> EvalResult(passed, reason, evidence)`；实现若干规则：`tool_ok`（兼容现状）、`shell_exit_zero`、`file_exists`、`file_contains` |
| **工作目标** | **能力：** 给定证据可判定过/不过。**概念：** 规则引擎。**I/O：** 结构化结果。**边界：** 不调模型。**关系：** 供节点调用。 |
| **如何测试** | pytest 各规则正反例 |

### 步骤 V2 — acceptance 挂到计划步（解析/存储）

| 栏 | 内容 |
|----|------|
| **做什么** | 扩展 plan 表示：每步可选 acceptance（JSON 或并行 `plan_acceptance: list`）；plan/replan 的 prompt 可选产出简单 acceptance；`Plan`/`from_state` 支持 |
| **工作目标** | **能力：** 步知道「怎样算完成」。**边界：** 模型产不出时用工具类型默认准则。**关系：** V1 消费。 |
| **如何测试** | 解析往返；缺省回退 |

### 步骤 V3 — evaluate 节点 + 图边（单步环）

| 栏 | 内容 |
|----|------|
| **做什么** | `make_evaluate_node`；`tools → evaluate → {reason \| replan?}`；配置 `PLAN_STEP_MAX_RETRIES`；fail 时写 `plan_blockers`/日志且 **暂不**用工具成功自动 +1（改为 evaluate pass 才推进） |
| **工作目标** | **能力：** 单步验证环跑通。**概念：** 检查再行动。**边界：** 本步可不接任务级门禁。**关系：** 依赖 V1/V2；与 replan 协作。 |
| **如何测试** | 假模型：故意失败→重试→通过；达上限→replan |

### 步骤 V4 — 与硬进度解耦切换

| 栏 | 内容 |
|----|------|
| **做什么** | Settings：`PLAN_ADVANCE_MODE=tool_success\|eval_pass`（默认可先 `eval_pass` 对需验收的步，其它步仍 tool_success）；文档说明 |
| **工作目标** | **能力：** 可回滚到旧推进策略。**关系：** 降低风险。 |
| **如何测试** | 两模式单测 |

### 步骤 V5 — 失败原因回喂 reason

| 栏 | 内容 |
|----|------|
| **做什么** | evaluate fail 时注入短块：`[eval_failed] step=… reason=…` 进下一轮 reason 上下文（或 HumanMessage 旁注） |
| **工作目标** | **能力：** 重试不盲跑。**关系：** 接 V3。 |
| **如何测试** | 断言下一轮 prompt 含失败原因 |

---

## 3b. 后置切片（重规划 · 2026-11-30）— **未编码，待用户点名**

### V6 — 任务级 `verify_task`（收工门禁）

| 栏 | 内容 |
|----|------|
| **做什么** | 在 `app/evaluation/` 新增 **`verify_task(state) -> {passed, reason, ...}`** 纯函数；挂载二选一（实现时再定）：① **summarize 节点开头**先调，不过则改路由回 **已有 reason**（不新建 reason）；② 或独立薄节点插在 summarize 前。可开关。 |
| **工作目标** | **能力：** 整单「看起来做完」但证据不足时不许成功收工。**概念：** 单步评价 ≠ 任务级门禁。**I/O：** 读 plan 进度 + 近期工具/日志证据 → pass/fail。**边界：** 不是新 reason；默认规则、少 LLM。**关系：** 在 V0～V5 单步环之上。 |
| **完成依据（推荐分层，可配置）** | 见下方「任务完成依据」。 |
| **如何测试** | 假模型：计划含测但未跑测/测红 → 挡收工并回 reason；测绿或门禁关闭 → 放行 summarize |

**任务完成依据（V6 判定用，不是「评级打分」）：**

1. **硬进度：** 若未 skip，则计划步应全部 `done`（或显式允许部分完成的配置）。  
2. **测试证据（若门禁开启 / 步骤文案含测·pytest·test）：** 近期 `run_shell`（或约定工具）结果中存在 **exit_code=0** 的测试类命令；缺证据或非 0 → fail。  
3. **可选产物：** 若配置了关键 path，则 `file_exists` / `file_contains`。  
4. **明确不做（MVP）：** 用 LLM 给任务「打分/评级」；不以聊天里模型自称「做完了」为准。

### V6b — 瞬时失败 vs 逻辑失败（工具级重试）**【新增后置】**

| 栏 | 内容 |
|----|------|
| **做什么** | 区分错误类：`transient`（超时/网络/连接类）→ **同一次 tools 内自动再执行工具**（有限次数，不累加「逻辑步重试」或单独计数）；`logic`（exit≠0、内容不对、error: 业务）→ **回 reason** + `last_eval`（现有路径）。白名单/错误码可配置。 |
| **工作目标** | **能力：** 网络抖一下不浪费一轮 reason。**概念：** 工具级重试 ≠ 计划步重试。**边界：** 无法可靠分类时当 logic。**关系：** 插在单步 evaluate 之前或并行分类。 |
| **如何测试** | 注入 timeout/连接错误 → 自动重试后成功且 step_retry 不涨；逻辑失败 → 仍进 reason |

### V7 — 效率：按工具类型门控

| 栏 | 内容 |
|----|------|
| **做什么** | 写改类（`write_file`/`str_replace`/`run_shell`）重验；纯读（`read_file`/`grep`）可跳过或仅 `tool_ok` |
| **如何测试** | 读类不触发业务重规则；写类触发 |

### V8 — 可选 `llm_judge`（默认关）

| 栏 | 内容 |
|----|------|
| **做什么** | 仅当 acceptance 标明且开关打开时，模型只输出 pass/fail+一句理由 |
| **如何测试** | 假模型 judge；规则优先路径仍绿 |

### V9 — 评测加厚 + Demo

| 栏 | 内容 |
|----|------|
| **做什么** | CA7/hard 增题；`scripts/demo_eval_loop.py`；可选 live |
| **如何测试** | offline 绿；live 抽查 |

### V10 — 文档收尾

| 栏 | 内容 |
|----|------|
| **做什么** | 知识文、待办归档、records、与 LEARN-LG 交叉链接 |
| **如何测试** | 清单勾完 |

**建议实施顺序（点名时）：** V6 → V6b → V7 → V8 → V9 → V10（可调）。

---

## 4. 涉及文件（后置预计）

| 路径 | 改动 |
|------|------|
| `app/evaluation/verify_task.py`（新）等 | 任务级门禁；瞬时分类与工具重试 |
| `app/graph/nodes.py` / `build.py` | summarize 入口或薄节点；tools 内瞬时重试 |
| `app/config.py` / `.env.example` | 门禁开关、瞬时重试次数、类型白名单 |
| `tests/test_*eval*` / `test_verify_task*` | 单测 |
| `doc/knowledge/*`、待办、归档 | V10 |

---

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 评价过严死循环 | 步重试上限 + replan 上限 + 可关评价/门禁 |
| 变慢 | V7 类型门控；瞬时重试有上限 |
| 瞬时误判为逻辑 | 白名单保守；不明则 logic |
| HITL 混淆 | 门禁≠审批 |

---

## 6. 验收清单

- [x] V0～V5（单步环 + 模式开关 + 回喂）  
- [x] V6 `verify_task` 可开关（节点在 summarize 前；默认 `PLAN_VERIFY_TASK_ENABLED=false`）  
- [x] V6b 瞬时/逻辑分流（`classify_tool_outcome` + tools 内重试）  
- [x] V7 类型门控（纯读→tool_ok；写/shell 可重规则；`PLAN_EVAL_LIGHT_READ`）  
- [x] V8 `llm_judge`（默认关；`PLAN_EVAL_LLM_JUDGE_ENABLED`）  
- [x] V9 Demo + 回归 + hard 扩展 **120** + 全量联调抽查  
- [x] V10 文档收尾（知识总览、提纲交叉、待办归档、records）  

---

## 7. 确认记录

- 已确认并落地：评价挂 tools 内；`step_retry=3`；工具成功≠业务合格；`app/evaluation/` 平级包。  
- **2026-11-30 后置：** V6 `verify_task`、V6b 瞬时重试、V7 轻读、V8 `llm_judge`、V9 评测、V10 收尾。  
- 大项 **VERIFY-LOOP 关闭**；下一主学 **LEARN-LG**。
