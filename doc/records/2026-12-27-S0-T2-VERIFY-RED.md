# S0-T2 VERIFY-RED 固化误判与同批修复记录（2026-12-27）

## 1. 复现与修复目标

在 `app/evaluation/verify_task.py` 的 `verify_edit_evidence` 中，原逻辑使用 `any(code == 0 for _, _, code in attempts)`，只要最后一次写入之后**任意一次**测试返回 `exit_code=0`，即便后续全量测试退出 1、或测试命令实际只运行了 0 个用例，仍会被判为通过放行。

本切片按 TDD（测试驱动开发）顺序：先保留真实 `run_shell` / `str_replace` / `write_file` 原始工具消息格式补齐 8 条回归用例，在修复前跑命令 B 重现红灯，再同批修复并回归命令 B 与命令 A。

## 2. 新增回归样本覆盖（`tests/test_verify_gate.py`）

保留了与真实工具输出格式一致的原始 `ToolMessage` 样本（含常量 `RAW_PARTIAL_GREEN_THEN_FULL_RED`）：

1. **局部退出 0 → 全量退出 1（核心误判）**：先跑 `pytest tests/test_pager.py -q`（`exit_code=0`），再跑 `pytest -q`（`exit_code=1`）→ 修复前误判通过，修复后拦截并回喂失败末尾。
2. **全量退出 1 → 未改代码改跑局部退出 0（反向误判）**：先全量失败，不改代码仅跑局部绿 → 修复前误判通过，修复后拦截。
3. **同命令重跑变绿（防误伤）**：同一测试命令先退出 1 后原地重跑退出 0 → 放行。
4. **修改后未复测**：写入 A → 全量退出 0 → 再次修改 B 不复测 → 拦截。
5. **零用例（退出 0 + `Ran 0 tests`）**：有测试文件的仓库运行 `unittest discover` 退出 0 但 `Ran 0 tests` → 修复前误判通过，修复后拦截。
6. **零用例组合（局部退出 0 → `pytest -k typo` 退出 5）**：修复前误判通过，修复后拦截。
7. **覆盖式写入（`write_file`）**：分别验证局部 0 后全量 1（修复前误判通过 → 修复后拦截）、改后未复测（拦截）、全量绿（放行）。
8. **纯解释任务**：工作区存在 `tests/` 时，`task_type="qa"` 只读解释、不写文件不跑测试 → 放行。

## 3. 核心代码修复（`app/evaluation/verify_task.py`）

- 新增 `_extract_shell_command`（提取规范化命令区分不同测试范围）与 `_is_zero_tests_output`（识别 `Ran 0 tests`、`no tests ran`、`collected 0 items`、`0 tests collected`）。
- 去掉 `any(code == 0)` 放行，改为按命令取最后一次写入后的**各自最后一次结果**：
  - 最近一次测试 `exit_code != 0` 或为零用例 → 立即拦截并回喂末尾 15 行；
  - 其余不同测试命令若最后一次仍是失败或零用例（未被同命令重跑通过）→ 立即拦截，防止局部绿覆盖全量红；
  - 无测试文件仓库仅出现 `exit_code=5` / 零用例且无真实失败时，仍沿用手动执行验证回退。

## 4. 实际验收结果

| 阶段 | 命令 | 结果 | 产物 |
|---|---|---|---|
| **修复前红灯（重现误判）** | 命令 B（`pytest tests/test_verify_gate.py tests/test_rbe_stale.py tests/test_read_before_edit.py tests/test_str_replace_diff_hint.py tests/test_routing_tiers.py -q`） | **5 failed, 72 passed**（退出码 1） | `artifacts/review/s0_t2_cmdB_red.log` |
| **修复后绿灯** | 命令 B | **77 passed, 0 failed**（2.54s，退出码 0） | `artifacts/review/s0_t2_cmdB_green.log` |
| **全量离线回归** | 命令 A（`RUN_INTEGRATION=0`） | **1076 passed, 10 skipped, 0 failed**（71.68s，退出码 0） | `artifacts/review/s0_t2_cmdA.log`、`artifacts/review/results.xml` |
