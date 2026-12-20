# VERIFY-GATE T2 回归复测记录（2026-12-19）

**结论：** 题级通过 **8/12（67%，与 TOOLCALL-ROBUST T3 持平）**，单次通过 **13/24（54%，历史最高）**。门禁共在 **5 次运行里挡收尾 8 次，其中 3 次被挡后最终通过**；0 次上下文超长异常；`budget_exceeded` 从 2 升到 4（符合计划中的风险预期）。

- 报告：`artifacts/eval_eng/20261219_174930_232447_live.json`（+ `.md`）
- 计划：[`../development/plans/2026-12-19-VERIFY-GATE-收尾前自检.md`](../development/plans/2026-12-19-VERIFY-GATE-收尾前自检.md)

---

## 1. 历次真模型回归对比

| 指标 | 基线（12-18） | TOOLCALL-ROBUST T3 | VERIFY-GATE T2（本轮） |
|------|---------------|--------------------|------------------------|
| 报告 | `20261218_211754_370210_live` | `20261218_233727_680937_live` | `20261219_174930_232447_live` |
| 题级通过（pass@2） | 6/12（50%） | 8/12（67%） | **8/12（67%）** |
| 单次通过 | 8/24（33%） | 12/24（50%） | **13/24（54%）** |
| 平均步数 | 3.8 | 8.4 | 8.8 |
| tool call 漏成正文 | 6 | 0 | 0 |
| VERIFY-GATE 挡收尾 | — | — | **8 次（5 次运行，3 次最终通过）** |
| `budget_exceeded` | 0 | 2 | 4 |
| 上下文超 8192 异常 | 0 | 0 | 0 |

与上一份对比：由挂变过 `fix_import_error`、`write_tests_for_existing`；由过变挂 `implement_stub_class`、`rename_across_files`（单题仍有随机波动，看趋势以单次通过率与门禁命中率为主）。

## 2. 本轮中修掉的评测环境问题

- **Agent 跑 `python -m pytest` 命中系统 Python**：系统 Python 未装 pytest，Agent 自动跑 `pip install pytest` 导致 Windows 子进程挂死。修法：`evals/eng/runner.py` 的 `eval_environment` 把 `Path(sys.executable).parent` 置顶到 `PATH`。
- **`run_eng.py` 探测端口写死 18000**：改为读 `get_settings().openai_base_url`，支持临时换端口绕开 Xshell 占用的 18000。

## 3. 观察与剩余问题

1. **`feature_across_modules` ×2 仍 1 步结束且 `gate=0`**：门禁没有触发，疑似 `task_clf` 未将其判为 `edit`（或同一步里 `str_replace` 全失败后 `terminate` 被其它路径放行），后续值得查一下。
2. **`budget_exceeded` 升到 4 次**（`config_and_code#1`、`edge_case_empty#1`、`fix_import_error#2`、`implement_stub_class#1`）：模型在 20 步内没收敛，主要卡在反复 `str_replace` 没改对或逻辑写错。
3. **无 8192 超长异常**，但输出被长度截断出现 2 次，CTX-8K 仍建议排在近期。
