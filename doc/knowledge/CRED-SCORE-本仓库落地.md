# CRED-SCORE：证据可信度（本仓库口径）

> **状态：** C0～C4 收口（2026-12-07）  
> **计划：** [`../development/plans/2026-12-07-CRED-SCORE-证据可信度分层.md`](../development/plans/2026-12-07-CRED-SCORE-证据可信度分层.md)  
> **学习：** [`CRED-SCORE-学习提纲.md`](CRED-SCORE-学习提纲.md)  
> **代码：** `app/context/credibility.py` · tools 后处理 · reason 一行用法提示

---

## 1. CRED 是什么

对**外来材料**（检索命中等）判断「值不值得当真」，用 `high` / `medium` / `low` 告诉模型。  
**口诀：** 可见性 ≠ 可信度；许可 ≠ 可信度；步骤验收 ≠ 证据权重。

---

## 2. 边界

| 概念 | 问的是 |
|------|--------|
| HITL | 许不许可做 |
| VERIFY | 步骤过没过 |
| suppress / committed | 看不看得见 |
| rewrite/clf `confidence` | 任务判断把握 |
| **CRED** | 外来证据信多少 |

---

## 3. 流水线（落地）

```text
ToolNode → make_tools_node 后处理
  → evaluate_tool_evidence(tool_name, content)   # 统一入口
       trust  → 不改（read_file 等）
       score_retrieval → 解析命中 → C1 → 正文嵌 [cred=…]
       skip → 不改（explore / 未知工具）
  → 可选写入 state.evidence_creds
  → …
  → surface_messages → build_model_context（标记已在消息里）
  → reason next_prompt 可选 + format_cred_usage_hint（极薄）
```

**原则：** 评估在证据摄入层；**reason 不背工具分策表**。

---

## 4. MVP 打谁

| 打 | 不打 |
|----|------|
| `semantic_search` 命中 | 整轮、摘要、Explore |
| | 沙箱确定性工具（trust） |
| | suppress 取消轮（不进表面） |

开关：`CRED_SCORE_ENABLED`（默认 true）。

---

## 5. 实现进度

- [x] C0 口径  
- [x] C1 规则纯函数  
- [x] C2 统一入口 + tools 后处理  
- [x] C3 极薄用法提示  
- [x] C4 文档/待办收口  

**后续：** 待办 `CRED-LLM`（LLM 裁判补规则）。
