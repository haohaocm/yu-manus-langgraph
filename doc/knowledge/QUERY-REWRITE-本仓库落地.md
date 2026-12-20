# QUERY-REWRITE：本仓库落地（提问整理）

> 状态：**Q0～Q3 收口**（2026-12-01）  
> 计划：[`../development/plans/2026-12-01-QUERY-REWRITE-提问整理.md`](../development/plans/2026-12-01-QUERY-REWRITE-提问整理.md)  
> 归一化学习：[`query归一化与改写缓存-学习提纲.md`](query归一化与改写缓存-学习提纲.md)

---

## 1. 解决什么

把用户口语整理成更清晰、可读的**任务文本**，再交给 PLAN-CLF / plan / reason。  
**不做**显式 plan 拆解；**不**决定要不要走 plan 节点。

---

## 2. 流水线

```text
原文
 → normalize（空白/标点/句首填料/句尾客套）
 → rules（寒暄/确认/短句 skip；模糊删除→澄清标记；否则低置信）
 →（低置信）llm 短调用 JSON
 → rewritten_text …
```

配置：`QUERY_REWRITE_ENABLED`（产品默认 **true**；false 时节点直通原文，`source=disabled`）。  
单测 `conftest` 默认设为 false，避免假模型脚本被改写调用多消耗一条回复；REWRITE 相关测例自行打开。

---

## 3. 图位置

```text
START → query_rewrite → task_clf → plan_clf → (plan →)? reason ⇄ tools …
```

- state：`query_rewrite_text/need_clarify/clarify_question/source/reason/confidence`
- `plan_clf` / `plan` 通过 `effective_user_task(state)` 读有效文本
- `need_clarify`：**只标记，不 interrupt**（无产品澄清 UI）
- SSE：`node=query_rewrite` 可看到上述字段预览

包：`app/rewrite/`（与 `app.classify` 平级）。

---

## 4. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_query_rewrite_q1.py tests/test_query_rewrite_q2.py -q
```

样例：`tests/fixtures/query_rewrite_samples.jsonl`

---

## 5. 明确不做（后续待办）

- **QR-CACHE**：改写结果缓存  
- **MSG-STITCH**：半截回车多段合并  
- 多轮澄清 UI；中英强行统一成一种语言  
