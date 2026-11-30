# VERIFY-LOOP V9

## 产出

- `scripts/demo_eval_loop.py`：离线打印评价 I/O  
- `tests/test_v9_verify_regression.py`：回归清单  

## 测试结果（2026-11-30）

```text
.\.venv\Scripts\python.exe scripts\demo_eval_loop.py
→ demo done（规则/轻读/瞬时/门禁/llm_judge 解析均有输出）

.\.venv\Scripts\python.exe -m pytest tests/test_plan_eval.py tests/test_eval_light_read.py tests/test_transient_retry.py tests/test_verify_task.py tests/test_llm_judge.py tests/test_v9_verify_regression.py tests/test_plan_replan.py tests/test_plan_prog.py -v
→ 55 passed in 1.75s
```

未跑 live；hard100 仍保持恰好 100 题未扩容（验证环以专用单测+Demo 覆盖）。
