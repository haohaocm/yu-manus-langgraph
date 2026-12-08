# 算法题评测（EVAL-CODE / DOGFOOD）

- **灵感来源：** Blind 75 / Grind 75 / NeetCode 等公开面试题**主题**（数组、哈希、双指针、栈、树、DP、图…）。  
- **题面与用例：** 仓库自写，**不**粘贴第三方题库原文。  
- **离线校验：** `pytest tests/test_algo_catalog.py` 跑参考解。  
- **给 Agent：** 使用 `AlgoCase.prompt` + 要求实现 `entry` 签名，再用同目录 cases 验收。

当前题量见 `catalog.py` 中 `get_algo_catalog()`。
