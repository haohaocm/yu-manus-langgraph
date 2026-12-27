# S0-T5 EVAL-SPLIT 分开决策与评分验收记录

日期：2026-12-27  
切片：`S0-T5 EVAL-SPLIT`（对应计划：[2026-12-26-Harness分阶段开发计划.md](../development/plans/2026-12-26-Harness分阶段开发计划.md#s0)）

---

## 一、实现要点

### 1. 补丁冻结与独立副本判分（`evals/eng/grader.py`）

- 新增 `FrozenPatch` 与 `freeze_patch(original, workdir)`：在任何隐藏判分逻辑运行之前，将工作区相对初始仓库的新增/修改/删除文件冻结为排序后的 `changed_files`、逐文件 sha256 前 12 位 `file_digests`（删除记 `"deleted"`）、16 位确定性 `patch_digest` 以及可读 unified diff。
- 新增 `grade_in_isolated_copy(task, workdir, answer)`：把冻结后的工作区复制到独立临时目录再拷入 `_eval_hidden/` 与变体跑判分，判完清理副本，保证 Agent 原运行工作区不被隐藏测试污染。

### 2. 分离 `production`（实际入口）与 `oracle`（已知难度对照）（`evals/eng/runner.py`）

- 新增只读可见入参对象 `VisibleTaskInput` 与 `visible_task_input(task)`：仅保留 `task_id`、`prompt`、`repo_dir`、`max_steps`，在类型层面剥离 `difficulty`、`hidden_tests`、`reference`、`mutants` 及全部判分规则。
- 新增 `_run_production_agent(visible, workdir, ...)`：开启 `LLM_ROUTING_ENABLED=true` 且传 `difficulty=None`，让系统按用户任务文本自动判档，绝不读取题库难度标签。
- 新增 `production` 协议分支 `_run_production_once`：
  - 只传 `VisibleTaskInput` 和可见工作区；
  - **禁用评分驱动的线上重试**（即使传 `escalate=True` 也只跑 1 次，`retry_source="none"`）；
  - 先 `freeze_patch` 冻结补丁与 `patch_digest`，再调用 `grade_in_isolated_copy` 独立判分；
  - `TaskRun` 新增结构化字段 `eval_protocol`、`difficulty_source`、`retry_source`、`patch_digest`、`tool_sequence`，并同步带出 S0-T4 的 `verification` / `verification_reason`，使完成状态、实际验证、隐藏评分三者可独立查询。
- 保留旧 `--route` 为 **`oracle`（已知难度对照）**：兼容原有 `run_task(task, route=True, escalate=...)` 行为与单测，显式标记 `eval_protocol="oracle"`、`difficulty_source="oracle_task_label"`、`retry_source="grader_low_to_mid"`（关闭升级时为 `"none"`）。

### 3. CLI 与报告显式标注（`evals/eng/run_eng.py`、`evals/eng/report.py`）

- `run_eng.py` 新增 `--production` 选项（与 `--route` 互斥，冲突返回退出码 2），并将 `--route` 帮助文案与输出档案明确标注为 `oracle` 对照模式；逐题输出新增 `ver=` 与 `patch=` 摘要。
- `report.py` 新增 `_infer_protocol_meta` 与 `_format_protocol_line`：
  - JSON 与 Markdown 报告显式记录并展示 `eval_protocol`、`difficulty_source`、`retry_source`；
  - 旧 `--route` 报告醒目标注 `oracle（已知难度对照）`、难度标签来源 `oracle_task_label` 与重试来源 `grader_low_to_mid`；
  - 兼容读取无新字段的历史 JSON 报告（`render_markdown` 与 `compare` 均无回归）。

---

## 二、验收结果

### 1. S0-T5 专项与路由评测回归

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_eval_split.py tests/test_eval_route.py -q
```

- 结果：**15 passed, 0 failed**（日志：`artifacts/review/s0_t5_eval.log`）。
- 6 条新增 S0-T5 专项用例覆盖：
  1. `test_s0t5_visible_task_input_strips_hidden_fields`：确认 `VisibleTaskInput` 仅含 4 个可见字段，彻底剥离 `difficulty` 与隐藏规则。
  2. `test_s0t5_production_invariant_to_difficulty_and_hidden_answers`：真实走完 `run_manus` + `TierInvoker` 固定模型回放（`read_file` → `str_replace` → `run_shell(pytest)` → `terminate`），将 `difficulty` 从 `easy` 改为 `hard` 并篡改 `hidden_tests` 与 `answer_keywords`，验证 `tool_sequence`、`route_tier`、模型档案序列与 `patch_digest` **100% 不变**，仅 `passed` 从 `True` 变为 `False`，且原工作区无 `_eval_hidden/` 污染。
  3. `test_s0t5_production_disables_grader_driven_retry`：隐藏判分失败且传 `escalate=True` 时，模型仅调用 1 次、`escalated=False`、`retry_source="none"`。
  4. `test_s0t5_oracle_report_explicitly_labels_difficulty_and_retry_source`：旧 `--route` 报告显式标注 `oracle`、`已知难度对照`、`oracle_task_label` 与 `grader_low_to_mid` / `已关闭评分驱动重跑`。
  5. `test_s0t5_production_report_and_legacy_report_compat`：`production` 报告标注完整，历史无协议字段的 JSON 报告可正常渲染与对比。
  6. `test_s0t5_cli_rejects_route_and_production_together`：同时传 `--route` 和 `--production` 返回退出码 2 并给出冲突提示。

### 2. 命令 C（12 题离线参考答案判分验真）

```powershell
.\.venv\Scripts\python.exe -m evals.eng.run_eng --dry-ref --no-save
```

- 结果：**12/12（100%）**，每题输出冻结补丁摘要与协议元数据行（日志：`artifacts/review/s0_t5_cmdC.log`）。

### 3. 命令 A（全量离线回归）

```powershell
$env:RUN_INTEGRATION="0"; .\.venv\Scripts\python.exe -m pytest tests -q -ra --tb=short --junitxml=artifacts/review/results.xml
```

- 结果：**1096 passed, 10 skipped, 0 failed**（日志：`artifacts/review/s0_t5_cmdA.log`）。
