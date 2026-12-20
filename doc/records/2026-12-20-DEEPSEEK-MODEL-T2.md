# DEEPSEEK-MODEL T2：DeepSeek 评测对照（2026-12-20）

- 全 DeepSeek：`LLM_PROFILE=deepseek python -m evals.eng.run_eng` → `artifacts/eval_eng/20261220_165418_993687_live.json`，日志 `artifacts/deepseek_all_run.log`
- 分级路由（low 本地 / mid、high DeepSeek）：`python -m evals.eng.run_eng --route` → `artifacts/eval_eng/20261220_165954_550618_live_route.json`，日志 `artifacts/deepseek_route_run.log`
- 模型：`deepseek-flash`（V4.1-Flash，关思考）；花费按**高峰价**（输入 2 / 缓存 0.04 / 输出 8 元每百万）计，空闲时段约减半

## 三组对照（12 题 × 1）

| 方案 | 通过 | 花费（高峰价） | 典型单题耗时（mid/high） | 备注 |
|---|---|---|---|---|
| 分级路由：本地 + 百炼 qwen（MULTI-AGENT-ROUTE T3） | 12/12 | ¥0.2523（全部节点） | 45～130 s | |
| **全 DeepSeek** | 11/12 | ¥0.8283（仅 reason 步） | **7～25 s** | `feature_across_modules` 4 步就收尾，隐藏测试没过 |
| **分级路由：本地 + DeepSeek**（当前默认） | **12/12** | ¥0.9255（全部节点；空闲价约 ¥0.46） | 18～38 s | low→mid 升级 1 次（`bugfix_off_by_one`） |

- 路由组：DeepSeek 调用 129 次、本地 60 次；low 3/3 本地一次过、花费 0；mid 7/7 ¥0.7657；high 2/2 ¥0.1598。
- 运行时报告里「云端调用 0」是统计 bug（只认 `cloud` 档案名），已修为「凡非 local 都算云端」，上面数字为按 JSON 重算。

## 结论

1. **DeepSeek 快、能力够**：mid/high 题单题 20～40 s，约为百炼 qwen 的 1/3；路由组 12/12。
2. **DeepSeek 贵**：高峰价输入是 qwen 的 5 倍、输出 3.3 倍，同样 12 题花费约 qwen 路由组的 3.7 倍；空闲时段约 1.8 倍。
3. 选型取舍：**要速度 → DeepSeek；要省钱 → 百炼 qwen**。路由档位只改 `.env` 即可切换，如 `LLM_TIER_MID=cloud` + `LLM_TIER_HIGH=deepseek`（中档省钱、难题求快求稳）。
4. 局限：每题 1 次；`deepseek-v4-pro` 未录单价、未评测。
