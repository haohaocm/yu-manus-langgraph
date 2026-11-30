# 验证环 I/O 设计表

> 与落地总览一并维护：[`验证环-本仓库落地.md`](验证环-本仓库落地.md)

## 概念

| 词 | 含义 |
|----|------|
| **acceptance** | 「这一步怎样算业务合格」的验收条件（规则描述），不是散文总结 |
| **工具成功** | 工具契约层：未返回 `error:`、调用跑通 |
| **业务合格** | 验收层：返回内容/副作用满足 acceptance（或默认准则） |
| **step_retry_count** | 当前计划步已连续评价失败次数；默认上限 **3** |
| **last_eval** | 最近一次评价快照：`passed` / `reason` / `rule` / `step_index` |

## State 字段（图字典）

| 字段 | 类型 | 写入方 | 读出方 |
|------|------|--------|--------|
| `step_retry_count` | int | tools 内评价失败 +1；推进成功清 0；replan 清 0 | 达上限→标 failed→replan |
| `last_eval` | dict | tools 内每次评价后 | reason 注入失败原因 |
| `plan_acceptance` | list[dict]（可选） | plan/replan（后置） | evaluate 按当前步取 |

## acceptance 形状（规则）

```json
{"type": "tool_ok"}
{"type": "shell_exit_zero"}
{"type": "file_exists", "path": "outputs/a.txt"}
{"type": "file_contains", "path": "outputs/a.txt", "text": "hello"}
```

缺省：按本轮工具名推断（如 `run_shell`→先 tool_ok 再 shell_exit_zero；其它→tool_ok）。

## evaluate 纯函数 I/O

| | |
|--|--|
| **输入** | 当前 `Plan`、本轮 ToolMessage 列表、可选 acceptance、workspace |
| **输出** | `EvalResult(passed, reason, rule, evidence)` |
| **副作用** | 无（纯函数） |

## tools 节点内流程（MVP）

```text
执行 ToolNode
 → 对每个非 terminate 工具：
      evaluate（工具成功 ∧ 业务合格）
      pass → 推进 1 步，retry=0
      fail → retry+=1；写 last_eval
               retry < 3 → 保持当前步，回 reason
               retry >= 3 → 标 failed → 现有 replan 路由
```

## 代码位置

- 评价包：`app/evaluation/`（与 `app/plan/` 平级）  
- `evaluate.py`：单步规则；`verify_loop.py`：tools 后推进/重试  
- `verify_task.py`：任务级门禁；图节点 `verify_task` 在 summarize 前  

## 任务级依据（V6）

1. 硬进度全部 done（可关）  
2. 计划含测 / 或 `always`：测试类命令成功证据  
3. `plan_verify_files`：关键文件存在/包含  

开关：`PLAN_VERIFY_TASK_ENABLED`（默认 false）

## 重规则 vs 轻验（V7）

| | 含义 |
|--|------|
| **重规则** | `shell_exit_zero` / `file_exists` / `file_contains`（及日后 `llm_judge`）：查 exit、读盘、比内容 |
| **轻验** | 仅 `tool_ok`：返回不是 `error:` 即过 |
| **纯读优化** | `read_file`/`grep`/`list_dir`/`semantic_search` 等强制轻验（忽略步上重规则） |
| **写改** | `write_file`/`str_replace`/`run_shell` 等仍可走重规则 |
| 开关 | `PLAN_EVAL_LIGHT_READ`（默认 true） |

## LLM 裁判（V8）

- 仅当 `acceptance.type=llm_judge` **且** `PLAN_EVAL_LLM_JUDGE_ENABLED=true` 时，在契约通过后调模型  
- 输出：`PASS: …` / `FAIL: …`（或 JSON `passed`+`reason`）  
- 主路径规则评价不调 LLM；开关默认 **false**  

## 错误分类（V6b）

| 类 | 判定（对工具返回文本） | 行为 |
|----|------------------------|------|
| **transient** | `timed_out=true` / timeout / connection reset·refused / 502·503·504 / ETIMEDOUT 等关键词 | tools 内最多再跑 N 次；耗尽则改写为 `error: transient retries exhausted` |
| **logic** | `error:` 业务失败、exit_code≠0，或无法归类瞬时 | 不自动重跑 → 评价失败 → reason / 步重试 |
| **ok** | 其余 | 进入评价推进 |

## 边界（当前）

- 单步评价挂在 tools 后；任务门禁为独立薄节点  
- 不做 LLM 打分主路径  
- HITL 拒绝不在此处理（许可闸见 [`HITL-DYN-本仓库落地.md`](HITL-DYN-本仓库落地.md)；连拒升格 replan 在 tools 出口，非评价模块）  


