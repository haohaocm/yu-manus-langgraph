# TOOLCALL-ROBUST：工具调用稳定性

## 工作目标

EVAL-ENG 基线（pass@2 6/12）里有 12 次失败来自三类问题：tool call 漏成正文、转义把代码写坏、`write_file` 整文件覆盖丢内容。做完后：

- 模型输出了没被解析的 `<tool_call>` 时，**不再当成最终答复收尾**：先尝试宽容解析，解析不了就回喂「格式错误，请重发」，让模型再试一次。
- 写 `.py` 文件后**当场做语法检查**，写坏了就回滚并返回 `error`（带出错行），模型能看到并自己修。
- `write_file` 覆盖已有 `.py` 文件时，如果**删掉了原有的顶层函数或类**，直接拒绝并说明删了哪些。
- 工具描述和提示词把「`write_file` 会清掉没写进去的内容」「JSON 里怎么写换行和引号」讲清楚；总结时不再声称没有 `ok` 结果支撑的修改。
- 每一步都用 EVAL-ENG 复测，能分清「光靠提示词修了多少、靠框架兜底修了多少」。

**本刀不做**：不换模型、不改 vLLM 解析器；不改用文本补丁格式（Aider 式 search/replace 块，改动太大，留作备选）；不处理「没改就收尾」（归 VERIFY-GATE）。

## 问题定位

| 问题 | 根因 | 位置 |
|------|------|------|
| tool call 漏成正文 | 模型（Qwen2.5-32B-AWQ）在 JSON 参数里把三引号、换行转义写错，vLLM `--tool-call-parser hermes` 解析失败，把原文留在 `content`，`tool_calls` 为空 | 实验室 `start_qwen_vllm.sh`；本仓 `app/graph/nodes.py` `make_reason_node` 第 307 行附近 `on_text_only_finish`：只有文本就判为结束 → `route_after_reason` → verify_task → summarize |
| 转义写坏代码 | 同样是 JSON 转义出错，但这次解析成功了，`\\n`、坏掉的 `"""` 原样落盘 | `app/tools/fs_write.py` `write_text_safe` / `str_replace_safe`：只查大小和 NUL，写完直接返回 `ok` |
| 整文件覆盖丢内容 | 「在已有文件里加函数」用了 `write_file`，而且没先读文件（`add_function_with_tests#1` 的调用记录：write_file×2、run_shell、terminate，没有 read_file） | `fs_write.py` `write_file` 描述只说 "Create or overwrite"；`app/prompts.py` 规则 8 / 10 对「加函数」该用哪个工具有歧义 |
| 答复声称已修复 | summarize 看到漏出来的 `<tool_call>` 文本，就当作已经执行 | `app/prompts.py` `SUMMARIZE_PROMPT` 缺少「只陈述有 `ok` 结果支撑的修改」 |

另需排查：vLLM `--max-model-len 8192` 偏小，输出被截断时 JSON 会不完整，也会表现为「漏成正文」。T0 顺带记录 `finish_reason` 来确认。

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 |
|----|--------|----------|----------|
| **T0 描述与提示词** | `write_file` 的 docstring 写明「整个文件被替换，content 里没有的内容会被删除；修改或新增已有文件的一部分请用 `str_replace`」；`str_replace` 写明 `old` 必须和文件逐字一致（含缩进）。`prompts.py` 规则 8 改为「新建文件用 write_file；往已有文件加函数属于局部修改，用 str_replace 锚定在已有行上」，并新增「覆盖已有文件前必须先 read_file」「JSON 参数里换行写一次 `\n`，不要写成 `\\n`」。`SUMMARIZE_PROMPT` 加「只陈述有 `ok` 工具结果支撑的文件修改」。EVAL-ENG 记录每次运行是否出现 `finish_reason=length` | 先只靠提示词，量出它能修多少 | 单测：断言新文案在 docstring / prompt 里。真模型：`run_eng --repeat 2` 对比基线 6/12，看漏成正文、SyntaxError、cannot import 三个数的变化 |
| **T1 漏成正文兜底** | 新增 `app/graph/toolcall_fallback.py`：从 `content` 抽出 `<tool_call>…</tool_call>`，先 `json.loads`，失败再做常见修补（多一层的 `\\n` 等）后重试，只接受已绑定工具的名字。在 `make_reason_node` 里，`tool_calls` 为空且 content 含 `<tool_call>` 时：解析成功 → 填进 `ai.tool_calls` 正常执行；解析失败 → 不结束，追加一条「工具调用格式无法解析：<原因>；请重新发出，含引号或多行的代码优先用 str_replace 分小段改」，回到 reason（同一轮最多 2 次，超过按原逻辑结束） | 不会再「没干活就收尾」 | 单测（假模型）：合法的漏出调用被转成 tool_calls 并执行；不合法时回喂提示，且不进 summarize；超过重试次数正常结束；未绑定的工具名被拒。真模型：`bugfix_off_by_one` 等题复测 |
| **T2 写入守卫** | `fs_write.py`：① 写 `.py` 后用 `ast.parse` 检查，失败则回滚到原内容（新文件则删除），返回 `error: python syntax error line N: <该行>`，内容里出现字面量 `\n` 时提示可能多转义了一层；② `write_file` 覆盖已有 `.py` 文件时，对比新旧文件的顶层 def/class 名，有名字消失就拒绝：`error: would remove existing definitions [title_case]; use str_replace or include them`。两项都用 Settings 开关（默认开） | 写坏的代码和误删内容当场暴露并回滚 | 单测：语法错误被回滚、原文件不变；字面量 `\n` 给出提示；覆盖删掉函数被拒、保留全部函数时通过；非 `.py` 文件不受影响；开关关掉时恢复旧行为 |
| **T3 复测与记录** | `ensure_env` 后跑 `run_eng --repeat 2`，和基线、T0 的结果对比；写 `doc/records/` 记录；更新 EVAL-ENG 知识页与差距文档；测后 `stop_env` | 量化「提示词 vs 框架兜底」各贡献多少 | 报告落盘；记录里有三次结果的对比表（题级/单次通过率、漏成正文次数、SyntaxError 次数、覆盖被拒次数） |

请确认后我再开始编码。

---

## 进度（2026-12-18）

| 步 | 状态 | 测试结果 |
|----|------|----------|
| T0 | ✅ | 文案单测 5 项通过；真模型 pass@2 6/12 → **7/12**，单次 8/24 → 11/24；SyntaxError 3→1、覆盖丢内容 3→0、**漏成正文 6→6（提示词无效）**；截断 0（排除 8192 截断嫌疑） |
| T1 | ✅ | 兜底单测 10 项通过；真模型 pass@2 **8/12**，单次 **12/24**；**漏成正文 6→0**；兜底触发 4 次（解析 1、重试成功 3） |
| T2 | ✅ | 守卫单测 7 项通过；全量离线 747 passed（13 failed 与本刀无关：12 个需 bge、1 个旧 `test_version`） |
| T3 | ✅ | 真模型 pass@2 **8/12**、单次 **12/24**（与 T1 持平）；漏正文 0、失败里 SyntaxError 0、覆盖丢内容 0；守卫拦下 1 次语法错误；兜底触发 7 次全部接住；测后 stop_env |

记录：[`../../records/2026-12-18-TOOLCALL-ROBUST-T0-T3.md`](../../records/2026-12-18-TOOLCALL-ROBUST-T0-T3.md)。

**T2 实现取舍：** 守卫在落盘前检查（等价回滚、无需备份恢复）；`str_replace` 不查删定义（改名合法），且原文件本就不合法时允许分步修改。

**T1 实现取舍：** 重试放在 reason 节点内部（同一步重新请求），不改图连线；失败的中间回复和提示不写入 state，避免污染历史和 summarize 的本轮截取。

**新发现：** Agent 不再假完成后对话变长，T1 出现 1 次 `maximum context length is 8192 tokens`（T3 未复现）；`CONTEXT_TOKEN_BUDGET` 默认 0 不裁剪 → 待办 CTX-8K。剩余失败主要是改不完整、没读就改、失败后直接收尾 → 待办 VERIFY-GATE。
