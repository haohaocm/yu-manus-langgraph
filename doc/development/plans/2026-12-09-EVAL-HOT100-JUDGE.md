# EVAL-HOT100-JUDGE：真正确性校验 + Hot100 扩题

**状态：** 已实现（2026-12-09）  
**非目标：** 本切片不跑真模型 dogfood。

## 交付

| 步 | 内容 | 状态 |
|----|------|------|
| E0 | `compare.py` + `judge.py`；错解应 fail | ✅ |
| E1 | prompt 落盘约定；补 cases；invert 文案 | ✅ |
| E2 | Hot100：12 hard + 8 medium + 参考解 | ✅ |
| E3 | README / 待办；明确 judge≠print OK | ✅ |

## 验收

- [x] `judge_file` / `judge_reference`；故意错解失败  
- [x] special / 无序比较统一  
- [x] hard≥10；`pytest tests/test_algo_catalog.py tests/test_algo_judge.py` 绿  
- [x] 未启动真模型  

## 后续（需点名）

- dogfood 脚本改为写完后调 `judge_file`  
- 继续扩 Hot100 剩余主题  
