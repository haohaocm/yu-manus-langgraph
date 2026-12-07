# ERR-1：工具失败回喂（本仓库口径）

> **状态：** E0～E3 收口（2026-12-07）  
> **计划：** [`../development/plans/2026-12-07-ERR-1-工具失败回喂加强.md`](../development/plans/2026-12-07-ERR-1-工具失败回喂加强.md)  
> **代码：** `app/evaluation/tool_failure_feedback.py` · `make_tools_node` / `make_reason_node`

---

## 1. 是什么

工具**契约失败**后，整理成 `last_tool_errors`，在 reason 的 next_prompt 拼 `[tool_failed]` 短块，帮助模型改参数或换工具。  
对话里仍有完整 `ToolMessage`；ERR-1 负责**结构化短摘要**。

---

## 2. 与邻近能力

| 能力 | 管什么 |
|------|--------|
| 瞬时重试 | 超时/网络同节点再跑（ERR-1 在其后） |
| VERIFY `[eval_failed]` | 业务验收没过 |
| HITL 拒绝 | 人不批准 |
| **ERR-1 `[tool_failed]`** | 工具本身报错摘要 |

---

## 3. 流水线（落地）

```text
ToolNode → 瞬时重试 → CRED（可选）
  → build_tool_failure_records → state.last_tool_errors（本轮覆盖）
  → …
  → reason next_prompt += format_tool_failed_block(...)
  → 模型
```

开关：`TOOL_FAILURE_FEEDBACK_ENABLED`（默认 true）。

---

## 4. 进度

- [x] E0 口径  
- [x] E1 摘要纯函数  
- [x] E2 tools 后处理写 state  
- [x] E3 reason 拼块 + 收口  
