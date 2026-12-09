# DOGFOOD-JUDGE（2026-12-09）

**状态：** ✅ **judge_passed=4/4**（含 2 hard）  
**方法：** `/agent/run` 写 `outputs/{entry}.py` → 本机 `judge_file` 对照 catalog  
**环境：** 启 Qwen+bge + 隧道 + `:8200`；测后 `stop_env -AlsoApp`

## 结果

| 题 | 难度 | Agent status | HITL | judge |
|----|------|--------------|------|-------|
| climbing_stairs | easy | completed | 否 | PASS 4/4 |
| coin_change | medium | completed | 否 | PASS 5/5 |
| trapping_rain_water | hard | completed | 否 | PASS 5/5 |
| first_missing_positive | hard | completed | 否 | PASS 5/5 |

脚本：`artifacts/_tmp_dogfood_judge.py` → `_tmp_dogfood_judge_result.json`

## 结论

独立判题路径可用：不以 Agent 自报为准；hard 亦可绿。
