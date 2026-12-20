# reason 节点执行流程

> 对照源码：`app/graph/nodes.py` · `make_reason_node`  
> 用途：学习 / 今日工作日志附图；随代码变更请同步改图。

## 流程图

```mermaid
flowchart TD
  A[进入 reason] --> B{thread 已取消?}
  B -->|是| C[写 cancelled / step_logs<br/>跳过模型]
  B -->|否| D[step = step + 1]
  D --> E{step > max_steps?}
  E -->|是| F[budget_exceeded<br/>写 AIMessage 结束原因]
  E -->|否| G[SessionMemory.surface_messages<br/>过滤可见历史]
  G --> H[build_model_context<br/>近窗 + 可选滚动摘要]
  H --> I[拼 next_prompt 块]
  I --> I1[plan_ctx]
  I --> I1b["[workspace] abs"]
  I --> I1c["[long_mem] 截断摘要"]
  I --> I1d["[reason_policy] 按 task_type"]
  I --> I2["[eval_failed] 若有"]
  I --> I3["[verify_task_failed] 若有"]
  I --> I4["[tool_failed] 若有 ERR-1"]
  I --> I5[cred_usage 若有]
  I --> I6[NEXT_STEP_PROMPT]
  I1 --> J
  I1b --> J
  I1c --> J
  I1d --> J
  I2 --> J
  I3 --> J
  I4 --> J
  I5 --> J
  I6 --> J[组装 invoke_messages:<br/>System + ctx.messages + Human next_prompt]
  J --> K{要 dump 投影?}
  K -->|是| L[dump_projected_messages]
  K -->|否| M
  L --> M[按 task_type 过滤工具后 bind_tools.invoke]
  M --> N{有 tool_calls?}
  N -->|是| O[返回 AIMessage<br/>status=running<br/>更新摘要字段]
  N -->|否| P[on_text_only_finish<br/>标完成类终态]
```

## next_prompt 拼块（源码位置）

**不是**单独的「拼 next_prompt」总函数：组装写在 `reason()` **闭包内部**。

### 流程图

```mermaid
flowchart TD
  S[surface + build_model_context 已完成<br/>得到 ctx.messages] --> P

  P[format_plan_context → plan_ctx]
  P --> E{last_eval.passed<br/>是 False?}
  E -->|是| E1[拼 eval_block<br/>eval_failed]
  E -->|否| E2[eval_block = 空]
  E1 --> T
  E2 --> T

  T{last_task_verify.passed<br/>是 False?}
  T -->|是| T1[拼 task_block<br/>verify_task_failed]
  T -->|否| T2[task_block = 空]
  T1 --> F
  T2 --> F

  F[format_tool_failed_block<br/>last_tool_errors]
  F --> F1{有失败记录?}
  F1 -->|是| F2[tool_fail_block 非空]
  F1 -->|否| F3[tool_fail_block = 空]
  F2 --> C
  F3 --> C

  C[format_cred_usage_hint<br/>ctx.messages]
  C --> C1{近窗含 cred= ?}
  C1 -->|是| C2[cred_hint 非空]
  C1 -->|否| C3[cred_hint = 空]
  C2 --> N
  C3 --> N

  N[NEXT_STEP_PROMPT 常量<br/>几乎总有]
  N --> J[按固定顺序放入列表:<br/>plan_ctx, eval_block, task_block,<br/>tool_fail_block, cred_hint, NEXT_STEP]

  J --> K[过滤: 丢掉空字符串]
  K --> L["next_prompt = join 用空行 \\n\\n"]
  L --> M[HumanMessage content=next_prompt]
  M --> I[invoke_messages =<br/>System + ctx.messages + Human]
```

### 步骤说明

1. 算出各字符串（空则表示本轮没有这块）；  
2. `chunks = [c for c in (...) if c]` 丢掉空串；  
3. `next_prompt = "\n\n".join(chunks)`；  
4. 放进 `HumanMessage(content=next_prompt)`，与 `SystemMessage` + `ctx.messages` 一起 `invoke`。

| 块 | 怎么来的 | 何时非空 |
|----|----------|----------|
| `plan_ctx` | `format_plan_context(...)`（`app/plan/format_context.py`） | 有计划且未 skip 时通常有内容 |
| `eval_block` | reason 内 f-string | `last_eval.passed is False` |
| `task_block` | reason 内 f-string | `last_task_verify.passed is False` |
| `tool_fail_block` | `format_tool_failed_block(last_tool_errors)` | ERR-1 本轮有工具契约失败 |
| `cred_hint` | `format_cred_usage_hint(ctx.messages)` | 近窗正文里已有 `[cred=` |
| `NEXT_STEP_PROMPT` | `app/prompts.py` 常量 | **几乎总有**（固定「下一步」指令） |

**和会话历史的分工：**  
- `ctx.messages`：近窗对话/工具原文（含失败 ToolMessage）；  
- `next_prompt`：本轮额外「指令条」——计划进度、各类失败短块、CRED 用法、下一步提示。  
二者一起喂模型，不是把用户原句再复制进 next_prompt。
