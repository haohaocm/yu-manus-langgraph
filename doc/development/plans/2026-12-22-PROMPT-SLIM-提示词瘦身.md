# PROMPT-SLIM：提示词瘦身（2026-12-22）

## 工作目标

- 做完后：`reason`（推理）节点每步发送的 `NEXT_STEP_PROMPT` 从「无论什么任务都整段发 ~2500 token」改为「**核心短块 + 按需拼装**」——没有计划不发计划游标段、没开 MCP 不发 MCP 流程段、纯问答（`qa`）不发工作区读写工具路由段，同时把保留段里的重复表述压缩合并。
- 关键 I/O：新开关 `PROMPT_SLIM_ENABLED`（默认 `true`；设为 `false` 一键回退旧全量 `NEXT_STEP_PROMPT`）；保留原 `NEXT_STEP_PROMPT` 常量不动，确保现有 12 个历史单测零破坏。
- 本刀边界：只瘦身 `reason` 节点的 `NEXT_STEP_PROMPT` 注入路径；不改 `SYSTEM_PROMPT`、`PLAN_PROMPT`、`REPLAN_PROMPT`、`SUMMARIZE_PROMPT`；不改工具定义 schema；不删任何业务硬规则（绝对路径用 `workspace_info`、改前先读、`str_replace` vs `write_file`、JSON 转义防双斜杠、`terminate` 双结局等全部保留）。

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 | 状态 |
|----|--------|----------|----------|------|
| T0 | **按需拼装 + 压缩表述 + 开关回退**：原来 `make_reason_node` 每步无条件把整段 `NEXT_STEP_PROMPT`（约 6800 字符）拼进 `HumanMessage`。改为在 `app/prompts.py` 新增 `build_next_step_prompt(*, has_plan, task_type, has_mcp, has_persisted, has_projection, slim)`，按当前轮次实际需要动态拼装 6 个精简块：① **核心块**（总是发：选工具 / 并行读 / 不编造路径与内容 / `terminate` 的 `success`/`abandon` 结局）；② **计划游标块**（仅 `has_plan=True` 时发：硬进度优先于聊天历史、跟 `→` 步骤、不自造 replan）；③ **只读工具路由块**（仅 `task_type != "qa"` 时发：`workspace_info` / `grep` / `semantic_search` / `explore_codebase` / `read_file` / `list_dir`）；④ **写文件与 Shell 块**（仅 `task_type in {"edit", "general"}` 时发：`str_replace` 优先、`write_file` 覆写警告、JSON 单反斜杠转义、`run_shell` 先改后测）；⑤ **MCP 块**（仅 `has_mcp=True` 时发：`mcp_list_tools` → `mcp_tool_schema` → `mcp_call`）；⑥ **大结果 / 投影提示块**（仅 `has_persisted` 或 `has_projection` 为真时发）。`slim=False`（对应 `PROMPT_SLIM_ENABLED=false`）时原样返回旧 `NEXT_STEP_PROMPT`。同步更新 `is_reason_control_human` 识别瘦身块前缀 `[next_step]`，防止被误当成用户问题。涉及：`app/prompts.py`（`build_next_step_prompt`、`is_reason_control_human`）、`app/graph/nodes.py`（`make_reason_node` 拼装段，把 `bound_tools` 提前以判断 `has_mcp`）、`app/config.py`（`prompt_slim_enabled`）、`.env.example` | 典型改码题（无计划、无 MCP）每步提示词缩短 50% 以上；纯问答（`qa`）缩短 80% 以上；开关关闭可一键回退 | 新增 `tests/test_prompt_slim.py`：测 4 种 `task_type` × `has_plan` × `has_mcp` 组合下按需块出现/不出现、字符数显著下降；关键规则守卫断言（`workspace_info`、`read_file`、`str_replace`、防双转义、`terminate`、硬进度优先）；`is_reason_control_human` 识别瘦身块；`PROMPT_SLIM_ENABLED=false` 回退全量；全量离线单测不回退 | ✅ 2026-12-22 |
| T1 | **真模型回归对照**（可选，点名再做）：测前 `ensure_env`；开启 `PROMPT_SLIM_ENABLED=true` 跑 EVAL-ENG 12 题 × 1 次（路由模式），与既有基线（12/12）对比通过率、平均步数、总 token 与花费；测后 `stop_env` | 验证瘦身后 12 题通过率不下降，量化 token 与花费节省 | `python -m evals.eng.run_eng --route`；记录写入 `doc/records/2026-12-22-PROMPT-SLIM.md` | ✅ 2026-12-22 |

请确认后我再开始编码。
