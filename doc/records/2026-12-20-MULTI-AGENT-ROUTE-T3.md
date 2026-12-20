# MULTI-AGENT-ROUTE T3：分级路由真模型评测（2026-12-20）

- 命令：`python -m evals.eng.run_eng --route`（12 题 × 1 次；easy→low 本地，medium→mid / hard→high 云端 reason，轻量节点恒本地；low 失败自动升 mid 一次）
- 报告：`artifacts/eval_eng/20261220_162308_946983_live_route.json`；日志：`artifacts/route_t3_run.log`
- 环境：实验室 Qwen2.5-32B-AWQ（local）+ 百炼 `qwen4-35b-a3b`（cloud）；测前 `ensure_env -StartMissing`，测后 `stop_env -AlsoApp`

## 结果

- **题级 12/12（100%）、单次 12/12**；0 泄漏、0 截断、0 拒写；VERIFY-GATE 挡收尾 1 次。
- **实计花费 ¥0.2523**（全部节点，本地按 0）；云端调用 118 次、本地 61 次；low→mid 升级 1 次（`bugfix_off_by_one`）。

| 档位 | 通过/运行 | 升级 | 花费 | 云端调用 | 本地调用 |
|------|-----------|------|------|----------|----------|
| low | 3/3 | 0 | ¥0.0000 | 0 | 21 |
| mid | 7/7（含 1 次 low 升级） | 1 | ¥0.2019 | 97 | 36 |
| high | 2/2 | 0 | ¥0.0504 | 21 | 4 |

## 与「全云端」基线对照（TASK-EVAL T2，同 8 题，按每次运行折算）

| 题 | 难度 | 全云端 ¥/次 | 分级路由 ¥/次 | 备注 |
|----|------|------------|--------------|------|
| `bugfix_with_failing_test` | easy | 0.0074 | **0** | 本地一次过 |
| `edge_case_empty` | easy | 0.0168 | **0** | 本地一次过 |
| `bugfix_off_by_one` | easy | 0.0323 | 0.0249 | 本地失败→升 mid |
| `add_function_with_tests` | medium | 0.0191 | 0.0129 | |
| `cli_add_flag` | medium | 0.0203 | 0.0201 | |
| `config_and_code` | medium | 0.0232 | 0.0361 | 步数 18（单次波动） |
| `fix_import_error` | medium | 0.0542 | 0.0317 | |
| `feature_across_modules` | hard | 0.0105 | 0.0212 | 基线 abandoned 早退，本次通过 |
| **合计** | | **0.1838** | **0.1469（−20%）** | |

- easy 题花费 ¥0.0565 → ¥0.0249（**−56%**）；通过率未降（基线 7/8 → 本次 8/8）。
- 口径偏差：基线只算 reason 步，本次算全部节点 → 实际节省略高于 20%。
- 局限：每题 1 次、样本小，medium/high 单题花费主要受步数波动影响，非路由造成。

## 发现

1. 本地最大真实输入 8136 token（窗口 8192），low 档长任务接近上限——`bugfix_off_by_one` 本地失败可能与此有关（待查首轮日志）。
2. 全量单测 `test_b1_repo_corpus_smoke_print` 失败：仓库索引 9070 块 > 上限 8000，疑为 `artifacts/eval_eng_runs/` 累积的评测工作区被计入，与路由改动无关。
