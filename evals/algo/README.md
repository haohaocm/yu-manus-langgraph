# 算法题评测（EVAL-CODE / Hot100 主题）

- **灵感来源：** LeetCode Hot100 / Blind 75 等公开面试题**主题**（数组、哈希、双指针、栈、树、DP、图、回溯…）。  
- **题面与用例：** 仓库自写，**不**粘贴第三方题库原文。  
- **落盘约定：** Agent 必须写 `outputs/{entry}.py`，函数名 = `entry`（`get_algo_catalog()` 会在 prompt 末尾自动附带）。  

## 真正确性：独立判题（不要只信 print OK）

| 模块 | 作用 |
|------|------|
| `compare.py` | 普通相等 / 三数之和规范化 / 异位词分组 / `set_eq` / 组合与排列集合 / 最长回文多解 |
| `judge.py` | `judge_file(path, case_id)` 加载实现，跑 **catalog 全部 cases** |
| `solutions.py` | 参考解（离线 pytest） |
| `catalog.py` | 题目录 |

```powershell
# 离线：参考解 + 判题器
.\.venv\Scripts\python.exe -m pytest tests/test_algo_catalog.py tests/test_algo_judge.py -q
```

判题示例（Agent 写出文件后，**本机**再跑，不依赖 Agent 自写 assert）：

```python
from evals.algo.judge import judge_file
r = judge_file("artifacts/agent_workspace/outputs/trap.py", "trapping_rain_water")
assert r.passed, r.summary()
```

联调 / 狗食：Agent 写文件 → `judge_file` 对照 catalog → 再认定成功。正式脚本：

```powershell
# 离线：参考解验判题链路（不启 Agent）
.\.venv\Scripts\python.exe scripts\dogfood_judge.py --dry-ref

# 真跑（需 ensure_env + :8200）：默认 4 题；可 --cases climbing_stairs,trapping_rain_water
.\.venv\Scripts\python.exe scripts\dogfood_judge.py --cases climbing_stairs,trapping_rain_water
```

结果默认写 `artifacts/dogfood_judge_result.json`。

## 规模

见 `get_algo_catalog()`：含 easy / medium / **hard≥10**（接雨水、最小覆盖子串、编辑距离、N 皇后计数等）。
