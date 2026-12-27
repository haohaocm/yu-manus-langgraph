# S0-T4 VERIFY-STATE 明确结束状态验收记录

日期：2026-12-27  
切片：`S0-T4 VERIFY-STATE`（对应计划：[2026-12-26-Harness分阶段开发计划.md](../development/plans/2026-12-26-Harness分阶段开发计划.md#s0)）

---

## 一、实现要点

### 1. 统一验证状态判定（唯一事实来源：`app/evaluation/verify_task.py`）

- 新增 `VerificationStatus`（`verified` / `failed` / `unverified` / `not_required`）、`VERIFICATION_VALUES`、`VerificationOutcome` 及核心判定函数 `resolve_verification_state(...)`。
- 明确把「运行是否结束（`status`）」与「结果是否经过自动化测试验证（`verification` + `verification_reason`）」拆开：
  - `cancelled` → `unverified`，保留取消原因（如 `user cancelled`）；
  - `budget_exceeded` → `unverified`，保留步数/预算/超时原因；
  - `waiting_hitl` → `unverified`，保留等待人工审批原因；
  - `abandoned` / `error` → `failed`，保留放弃或报错原因；
  - `completed` / `finished`：
    - 门禁连续拦截达上限后强制放行：存在实际测试失败（`tests:failed`）→ `failed`；缺失测试/过期/零用例/未重跑或跳过 AI 裁判 → `unverified`，绝不误报 `verified`；
    - 自动化测试通过（`tests:ok after last write` 或 `tests:ok`）且未放行/未跳过裁判 → `verified`（附 `proof:digest` 摘要）；
    - 无测试仓库的改代码（仅手动运行 `python -c` 或 `tests:not required`）→ `unverified`，允许收尾但不误报 `verified`；
    - 纯问答 / 只读探索（未改动文件、非 `edit` 任务）→ `not_required`，不要求写文件。

### 2. 图状态与短期记忆重置（`app/graph/state.py`、`app/context/memory_layers.py`）

- `ManusState` 新增短期字段 `verification` 与 `verification_reason`。
- `SHORT_TERM_KEYS` 与 `short_term_reset_values` 同步纳入这两个字段，保证续聊换 `run_id` 时重置，防止上一轮 `verified` 泄漏到新一轮。

### 3. API、SSE、页面与总结四处共用判定

- **图节点与总结（`app/graph/nodes.py`、`app/prompts.py`、`app/context/events.py`）**：
  - `make_verify_task_node` 写回 `verification`、`verification_reason` 及 `last_task_verify["verification"]`；
  - `make_summarize_node` 将 `验证状态` 与 `验证说明` 传入总结 prompt，更新 `SUMMARIZE_PROMPT` 禁止在 `unverified`/`failed` 时声称测试通过；`_fallback_answer` 同样保留验证状态；
  - `make_persist_run_node` 与 `app/context/events.py` 在 `run_end` 事件记录中一并落盘 `verification` 与 `verification_reason`。
- **API 与 SSE（`app/manus.py`、`app/main.py`）**：
  - `run_manus`（早退 / `waiting_hitl` / 正常结束）、`iter_manus_events`（早退 / `cancelled` / `error` / 正常 `done`）、`iter_manus_hitl_resume`（含 checkpoint 补全与 `done`）、`_summarize_node_update` 全部统一经 `resolve_verification_state` 输出 `verification` 与 `verification_reason`。
  - `AgentRunResponse` 新增 `verification`（默认 `"not_required"`）与 `verification_reason`（默认 `""`），向后兼容旧客户端。
- **前端页面（`app/static/chat/chat.js`、`app/static/chat/chat.css`、`app/static/stream/index.html`）**：
  - 新增 `formatDoneStatus(data)` 与 `.status-pill.warn` 样式，明确区分「已完成 · 已验证」「已完成 · 验证失败」「已完成 · 未验证」「已完成 · 无需验证」「已取消 · 未验证」「已达上限 · 未验证」，鼠标悬停和思考轨迹均展示 `verification_reason`；`/stream` 调试页同步展示 `验证=` 与原因。

---

## 二、验收结果

### 1. S0-T4 专项 + 命令 B

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_verify_state.py tests/test_verify_gate.py tests/test_rbe_stale.py tests/test_read_before_edit.py tests/test_str_replace_diff_hint.py tests/test_routing_tiers.py -q
```

- 结果：**91 passed, 0 failed**（8 条新增 S0-T4 专项用例 + 83 条既有门禁与路由用例，日志：`artifacts/review/s0_t4_cmdB.log`）。
- 8 条新增用例覆盖：
  1. `test_short_term_memory_resets_verification_fields`：续聊短期记忆重置 `verification` / `verification_reason`。
  2. `test_s0t4_waived_after_two_blocks_failed_tests_never_reports_verified`：测试失败连续拦截 2 次后放行 → `failed`，不误报 `verified`，总结器收到 `验证状态：failed`。
  3. `test_s0t4_waived_after_two_blocks_missing_tests_reports_unverified`：未跑测试连续拦截 2 次后放行 → `unverified`，不误报 `verified`。
  4. `test_s0t4_timeout_and_budget_exceeded_preserve_reason_and_unverified`：步数预算耗尽与超时 → `unverified`，保留原因且同步进总结器。
  5. `test_s0t4_cancelled_run_preserves_cancel_reason_and_unverified`：用户取消收尾 → `status=cancelled`、`verification=unverified`，保留 `user cancelled`。
  6. `test_s0t4_repo_without_test_files_never_reports_verified`：无测试仓库（手动执行或无测试提示）允许收尾，但标 `unverified`，绝不误报 `verified`。
  7. `test_s0t4_verified_when_automated_tests_pass_with_digest`：真改代码 + 自动化测试通过 → `verified`，同步透传至总结器。
  8. `test_s0t4_pure_qa_consistent_across_api_sse_summary_and_ui_assets`：纯问答不要求写文件，API（`POST /agent/run`）、SSE（`iter_manus_events`）、总结器与前端静态资产（`chat.js` / `stream/index.html`）四处一致为 `not_required`。

### 2. 命令 A（全量离线回归）

```powershell
$env:RUN_INTEGRATION="0"; .\.venv\Scripts\python.exe -m pytest tests -q -ra --tb=short --junitxml=artifacts/review/results.xml
```

- 结果：**1090 passed, 10 skipped, 0 failed**（日志：`artifacts/review/s0_t4_cmdA.log`）。
