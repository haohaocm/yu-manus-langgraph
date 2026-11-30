# VERIFY-LOOP V0～V5

## 结论

评价挂在 **tools 节点内**（非独立图节点）：工具成功 ≠ 业务合格；`step_retry_count` 默认上限 3；`last_eval` 失败回喂 reason。

## 产出

| 路径 | 作用 |
|------|------|
| `doc/knowledge/验证环-IO设计表.md` | acceptance / state I/O |
| `app/plan/evaluate.py` | 规则评价 |
| `app/plan/verify_loop.py` | 评价后推进/重试/标 failed |
| `PLAN_STEP_MAX_RETRIES` / `PLAN_ADVANCE_MODE` | 配置 |
| `tests/test_plan_eval.py` | 单测 |

## 测试

```text
.\.venv\Scripts\python.exe -m pytest tests/test_plan_eval.py tests/test_plan_prog.py tests/test_plan_replan.py -q
→ 31 passed
```

## 后置

V6 收工门禁、V7 类型门控、V8 llm_judge、V9/V10 评测与文档收尾。
