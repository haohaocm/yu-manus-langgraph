# SUMMARIZE-TURN-SCOPE：总结只看本轮

## 工作目标

同一 `thread_id` 多轮续聊时，`summarize` 节点的最终答复**只针对本轮问题**：

- 不再把上一轮的工具结果（如上一轮读 `README.md`）写进本轮答复；
- 不再因取到会话首条「你好」而每轮开头都问候。

根因：`summarize` 里 `_first_user_question(history)` 与 `_tool_results_digest(history)` 都扫**整个会话** `messages`；`step_logs` / `status` 本身每轮已重置，没问题。主修是**截本轮输入**，prompt 只做辅助。

**本刀不做**：不改 `messages` 存储结构；不改 reason 节点；不处理「reason 回答与 summarize 答复各存一条」的重复。

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 |
|----|--------|----------|----------|
| **T0** | `app/graph/nodes.py` 新增 `_current_turn_messages(messages)`：从最后一条真实 `HumanMessage`（跳过 `is_reason_control_human` 控制块）起截到末尾；`summarize` 用它取 `user_question` 与 `tool_digest`；无人类消息时退回全量 | 总结输入只含本轮问题与本轮 `ToolMessage` | 新增 `pytest tests/test_summarize_turn_scope.py`：历史含上一轮 `read_file(README)` + 本轮 `.env` `hard_deny`，断言 digest 只有 hard_deny、问题为最新一句；首轮单问不回归；控制块不被当成轮起点。回归 `pytest tests/test_tok1_sum.py` |
| **T1** | `app/prompts.py` 的 `SUMMARIZE_PROMPT` 补两条：只回答本轮问题、勿复述此前轮次；用户未问候则不加问候语 | 防模型从其它途径带入旧话题 | 单测断言 prompt 含上述约束；行为效果在 T2 验 |
| **T2（可选）** | `ensure_env -StartMissing` 后在对话壳同一对话：先问读 README 前 20 行，再问读 `.env` | 真模型下验证不串轮 | 期望第二轮只说 `.env` 被拒、无 README 摘要、无「你好」开头；测后 `stop_env -AlsoApp` |

## 进度

- **T0 ✅（2026-12-18）**：`_current_turn_messages` 落地；`pytest tests/test_summarize_turn_scope.py tests/test_tok1_sum.py` 8 passed；summarize/图相关回归 110 passed、3 skipped。
- **T1 ✅**：`SUMMARIZE_PROMPT` 补第 6、7 条（只答本轮、未问候不问候）；`test_summarize_turn_scope.py` 9 passed。
- **T2 ✅**：真模型同一 thread 先读 README、再读 CHANGELOG（第二轮改用普通文件，避免脚本读真实 `.env`），第二轮答复只讲 CHANGELOG，无 README 摘要、无「你好」。测后 `stop_env -AlsoApp`。
- 本计划收口。
