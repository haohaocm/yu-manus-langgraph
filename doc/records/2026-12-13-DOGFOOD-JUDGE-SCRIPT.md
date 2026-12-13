# JUDGE-SCRIPT / DOGFOOD-JUDGE 正式脚本（2026-12-13）

**状态：** ✅  
**产出：** `scripts/dogfood_judge.py`（取代 `artifacts/_tmp_dogfood_judge.py`）

## 验证

| 模式 | 题 | 结果 |
|------|-----|------|
| `--dry-ref` | climbing_stairs + trapping_rain_water | 2/2 PASS |
| 真跑 | climbing_stairs (easy) + trapping_rain_water (hard) | **judge_passed=2/2**；无 HITL；completed |

结果：`artifacts/dogfood_judge_result.json`  
测后：`stop_env.ps1 -AlsoApp`

## 注意

本机若设 `HTTP_PROXY`，脚本已对请求装空 ProxyHandler，避免 localhost 经代理 502。
