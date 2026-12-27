# S0-T3 VERIFY-PROOF 绑定验证版本验收记录

日期：2026-12-27  
切片：`S0-T3 VERIFY-PROOF`（对应计划：[2026-12-26-Harness分阶段开发计划.md](../development/plans/2026-12-26-Harness分阶段开发计划.md#s0)）

---

## 一、实现要点

### 1. 工具层结构化改动与验证证据（`app/evaluation/proof.py`）

- 新增 `app/evaluation/proof.py`，在**不改变 `ToolMessage.content` 原有文本**的前提下，为每条工具执行结果挂入 `ToolMessage.additional_kwargs["tool_proof"]`：
  - `tool` / `kind`（`file_write` / `shell` / `mcp` / `other`）
  - `changed_files`（改动文件相对路径清单）与 `file_digests`（逐文件 sha256 前 12 位摘要，删除记 `"deleted"`）
  - `content_digest`（整工作区 16 位确定性内容摘要）
  - `unknown_mutation`（是否可能产生未知副作用）
  - `check_scope`（`full` / `partial` / `manual` / `none`）、`command`、`exit_code`、`zero_tests`、`ok`
- `snapshot_workspace_digests` 使用 `os.walk` 原地剪枝跳过 `.git` / `.venv` / `__pycache__` / `.pytest_cache` / `node_modules` / `artifacts/event_logs|checkpoints|search_index|review` 与 `.ca1.bak` 等缓存文件，保证大工作区低开销且不把测试缓存误算为代码改动。
- `attach_tool_proofs` 自动将未被 `write_file`/`str_replace` 认领的磁盘差异归属到本轮的 `run_shell` 或非只读 MCP 工具，使 **Shell 改写文件** 同样拥有精确的 `changed_files`。
- `classify_check_scope` 只检查测试运行器（`pytest` / `unittest` / `npm test` / `cargo test`）之后的参数后缀，修复了 `python -m pytest -q` 中 `-m pytest` 误命中 pytest marker 筛选正则的边界问题。
- MCP 工具通过 `looks_readonly_mcp_call` 区分只读与非只读：只读元工具（`mcp_list_tools`、`mcp_tool_schema`）与只读目标调用记 `unknown_mutation=False`，其余成功执行的写/未知副作用 MCP 调用记 `unknown_mutation=True`。

### 2. 图节点接入（`app/graph/nodes.py`）

- `make_tools_node`：在工具调用前拍 `before_digests`，执行并完成瞬时重试后拍 `after_digests`，经 `attach_tool_proofs` 为每条 `ToolMessage` 挂载 `tool_proof`。
- `make_verify_task_node`：将 `wrote_files` 扩展为 `changed_paths(turn_messages)` 与 `proof_changed_paths(turn_messages)` 的并集，使**仅通过 Shell 改写文件**的任务同样触发改代码收尾验证门禁。

### 3. 版本绑定与跨改动复测门禁（`app/evaluation/verify_task.py`）

- `verify_edit_evidence` 优先读取 `tool_proof`（无挂载时由 `extract_tool_proof` 文本兜底）：
  - **改动推进失效**：任何成功的文件写、带 `changed_files` 的 Shell/MCP 改写、或 `unknown_mutation=True` 的未知副作用都会推进 `last_mutation_idx`，使此前全部测试证据自动作废。
  - **版本摘要防篡改**：当证据带有 `content_digest` 且 `workspace_root` 可读时，与当前工作区实时摘要比对；若内容漂移（例如外部静默修改）则标记为 `tests:stale after workspace change` 并拦截。
  - **必要检查各自最新结果 + 修复后必重跑**：除校验最后一次改动后每条命令各自最后一次结果均须 `exit_code == 0` 且非零用例外，还会核对本轮修复前曾失败过的检查——若此前全量测试失败，修复后只跑局部测试仍不放行（`tests:required check not rerun after fix`），必须重跑全量测试通过才允许放行。

---

## 二、验收结果

### 1. 命令 B（门禁与工具回归套件）

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_verify_gate.py tests/test_rbe_stale.py tests/test_read_before_edit.py tests/test_str_replace_diff_hint.py tests/test_routing_tiers.py -q
```

- 结果：**83 passed, 0 failed**（+6 条 S0-T3 端到端与行为验收用例，日志：`artifacts/review/s0_t3_cmdB.log`）。
- 6 条新增用例覆盖：
  1. `test_s0t3_tools_node_attaches_structured_proof_for_file_shell_and_mcp`：真实 `make_tools_node` 为 `write_file`、`run_shell`（局部与全量）、`mcp_list_tools`、`mcp_call` 挂载完整结构化 `tool_proof`。
  2. `test_s0t3_partial_green_full_red_fix_requires_full_rerun_to_pass`：局部绿 + 全量红不通过 → 修复后仅跑局部绿仍不通过 → 重跑全量绿通过。
  3. `test_s0t3_shell_file_rewrite_after_green_test_invalidates_proof_and_rerun_passes`：先写并跑绿 → `run_shell` 改写 `pager.py`（抓到 `changed_files=["pager.py"]`）使旧证据失效 → 跑测变红拦截 → 修复并重跑全量绿放行。
  4. `test_s0t3_shell_only_rewrite_triggers_verify_task_node_gate`：全程未用 `write_file`/`str_replace`，仅用 `run_shell` 改写文件，`make_verify_task_node` 仍拦截未测收尾。
  5. `test_s0t3_out_of_band_workspace_mutation_invalidates_digest`：测试通过后磁盘发生外部未知修改导致 `content_digest` 不一致 → 拦截 → 重跑测试对齐摘要后放行。
  6. `test_s0t3_unknown_mcp_mutation_invalidates_proof_but_readonly_mcp_keeps_it`：只读 MCP 调用保留旧测试证据；非只读 MCP 调用（`unknown_mutation=True`）使旧证据失效，重跑测试后放行。

### 2. 命令 A（全量离线回归）

```powershell
$env:RUN_INTEGRATION="0"; .\.venv\Scripts\python.exe -m pytest tests -q -ra --tb=short --junitxml=artifacts/review/results.xml
```

- 结果：**1082 passed, 10 skipped, 0 failed**（日志：`artifacts/review/s0_t3_cmdA.log`）。
