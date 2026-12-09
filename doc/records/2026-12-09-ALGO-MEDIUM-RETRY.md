# ALGO-MEDIUM-RETRY（2026-12-09 晚）

**状态：** ✅ medium **3/3** 全自动 `completed`，**无 waiting_hitl**  
**环境：** 实验室空闲后启 Qwen+bge；本机隧道 `18000/18001`；`ensure_env` 全绿；测后 `stop_env -AlsoApp`

## 结果

| 题 | 难度 | status | HITL | shell_ok | 约耗时 | thread_id |
|----|------|--------|------|----------|--------|-----------|
| product_except_self | medium | completed | 否 | 是 | 27.2s | algo-med-product_except_self-21701 |
| coin_change | medium | completed | 否 | 是 | 21.4s | algo-med-coin_change-21731 |
| longest_unique_substring | medium | completed | 否 | 是 | 24.5s | algo-med-longest_unique_substring-21756 |

**SUMMARY：** `completed_no_hitl=3/3`  
脚本：`artifacts/_tmp_algo_medium_retry.py` → `artifacts/_tmp_algo_medium_retry_result.json`

## 说明

- 上次中止原因为 vLLM 心跳崩溃（非题面）；本轮重启服务后一次跑通。  
- 验证：写信任 + shell 信任下 medium 亦可无人值守写文件+自测+terminate。
