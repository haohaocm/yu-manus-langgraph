# TOK-1：进模 token 硬上限

**计划：** [`../development/plans/2026-12-13-TOK-1-进模token硬上限.md`](../development/plans/2026-12-13-TOK-1-进模token硬上限.md)（**T0～T3 ✅**）  
**记录：** [T0](../records/2026-12-13-TOK-1-T0.md) · [T1+T2](../records/2026-12-13-TOK-1-T1-T2.md) · [T3](../records/2026-12-13-TOK-1-T3.md)

## 1. 要解决什么

投影（近窗 + 摘要）之后，`reason` 拼出的整包 `invoke_messages` 仍可能过大。  
TOK-1 在 **`llm.invoke` 之前**加总预算硬帽：超限则裁剪本轮副本，**不删** checkpoint 里的完整历史。

## 2. 和完备投影的关系

| 层 | 职责 |
|----|------|
| 投影 `build_model_context` | 决定「看见哪些回合 / 摘要」 |
| TOK-1 `trim_messages_to_budget` | 决定「看见的东西总共不能超过多少」 |

详见 [`完备投影-本仓库落地.md`](完备投影-本仓库落地.md)。

## 3. 开关

| 变量 | 默认 | 含义 |
|------|------|------|
| `CONTEXT_TOKEN_BUDGET` | `0` | 估算 token 上限；**0=关闭** |
| `CONTEXT_CHARS_PER_TOKEN` | `4` | `chars / 该值 ≈ tokens`（非真实 tokenizer） |

换模型时按上下文窗口**调宽**预算；宜宽不宜紧，避免误裁有用工具结果。

## 4. 裁剪优先级（摘要）

1. 保留 System、末条 NEXT_STEP、首条用户问  
2. 先压旧 `ToolMessage` 正文为短占位  
3. 再压其它非保护消息；必要时缩短首条用户  

超限**不会**因此自动 `budget_exceeded` 结束 run（只裁 + 可选 `step_logs`）。

## 5. 代码地图

| 路径 | 职责 |
|------|------|
| `app/context/token_budget.py` | `estimate_tokens` / `trim_messages_to_budget` |
| `app/graph/nodes.py` · `reason` | 拼好 invoke 后、调用模型前 trim |
| `tests/test_token_budget.py` | 估算与裁剪单测 |

## 6. 自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_token_budget.py -q
```

## 7. 烟测备忘（2026-12-13）

- 宽预算日常启用：**不易误裁**（长工具结果多半已落盘预览）。  
- **TOK-1-SUM ✅**：`summarize` 已挂 trim；工具摘要/步骤日志先截断（见 [TOK-1-SUM 记录](../records/2026-12-13-TOK-1-SUM.md)）。

## 8. 非本主题

- **CHUNK-AST / CHUNK-ROUTE**：检索侧怎么切文件  
- 真实 tokenizer / API `usage` 对账（可后置观测）  
- 超 token 强制结束 run（另刀）  
- **VEC-DB**：换外置向量库（后置）
