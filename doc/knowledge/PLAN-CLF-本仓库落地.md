# PLAN-CLF：本仓库落地（简单/复杂分流）

> 状态：**C0～C3 + C5 收口**；**C4 structured 已淘汰**（见 [`../development/淘汰与延后方案.md`](../development/淘汰与延后方案.md)）  
> 计划：[`../development/plans/2026-11-30-PLAN-CLF-简单复杂分类器.md`](../development/plans/2026-11-30-PLAN-CLF-简单复杂分类器.md)

---

## 1. 解决什么

用户首条消息要不要进显式 **plan** 节点：简单 → 直接 **reason**；复杂 → **plan** 再 reason。

---

## 2. 置信度怎么来的（规则）

对「简单信号 / 复杂信号」分别打分，再比分差：

| 结果 | 条件（直觉） |
|------|----------------|
| **高置信** | 一侧够强且明显领先（如强问答 vs 强改码） |
| **低置信** | 分接近、只有弱信号、或冲突 → **模糊带** |

不是「两个分类器投票」；hybrid 里高置信根本不调 LLM。

---

## 3. Hybrid（默认）

```text
规则
 ├─ confidence=high → 采用规则 need_plan
 └─ confidence=low  → 短调 LLM → 以 LLM 为准（失败回退规则）
```

配置：`PLAN_CLF_MODE=hybrid|rules|llm`

---

## 4. 图位置

```text
START → query_rewrite → task_clf → plan_clf → plan? → reason ⇄ tools …
```

- 读任务文本：优先 `query_rewrite_text`（见 QUERY-REWRITE）  
- `plan_clf` 节点写 `plan_clf_need/reason/source/confidence` + `step_logs`  
- SSE `node=plan_clf` 可看到上述字段  

包：`app/classify/`（与 `app.plan` / `app.rewrite` 平级）。

---

## 5. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_plan_clf_c1.py tests/test_plan_clf_c2.py tests/test_plan_clf_c3.py -q
```

黄金集：`tests/fixtures/plan_clf_gold.jsonl`

---

## 6. 明确不做

- **结构化首轮**（C4）— 职责不清、闲聊也费调用  
- **QUERY-REWRITE**（提问整理）— 已在 `app/rewrite/`，位于本节点之前；见 [`QUERY-REWRITE-本仓库落地.md`](QUERY-REWRITE-本仓库落地.md) 
