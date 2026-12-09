# DOGFOOD-JUDGE：真模型写题 + 独立判题

**状态：** ✅ 已完成（judge_passed=4/4）  
**目标：** Agent 写 `outputs/{entry}.py` 后，本机 `judge_file` 对照 catalog；只有 passed 才算绿。

## 步骤

1. 环境：`ensure_env`（缺则启实验室 + 隧道）  
2. 脚本：`/agent/run` → 工作区 `outputs/{entry}.py` → `judge_file`  
3. 选题：易/中/难各若干（控制题量防压垮 vLLM）  
4. 记录 + `stop_env -AlsoApp`  

## 验收

- 至少 1 题 hard 经 judge 绿，或明确记红因  
- 无「只信 print OK」路径  
