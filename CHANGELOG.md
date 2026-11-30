# Changelog

> 版本约定（自 1.11.30 起）：**`1.月.日`**（如 `1.12.01`），与日历对齐便于日记式发布。

## 1.11.30 — 2026-11-30

编排与安全主线加厚；学习笔记收口。

### 新增 / 强化

- **VERIFY-LOOP**：单步评价、瞬时重试、verify_task、可选 llm_judge；`app/evaluation/`
- **HITL-DYN**：MCP/动态风险分级、包装扩展、MCP 提案可读、连拒→replan；`reject_recovery`
- **PLAN-CLF**：`app/classify/` 规则+LLM+hybrid；图节点 `plan_clf`；structured 首轮淘汰
- **LEARN-LG**：`doc/knowledge/LangGraph学习笔记.md`
- 评测 hard 扩展至约 **126** 题；进度总览 / 淘汰备忘 / 当日工作日志

### 说明

- 默认 `PLAN_CLF_MODE=hybrid`；HITL / 验证环开关见 `.env.example`
- 下一优先建议：FE-OPT 或 QUERY-REWRITE（见 `doc/development/plans/2026-12-01-明日工作安排.md`）

## 0.0.1 — 2026-11-26

首个公开打包版本。

### 能力

- LangGraph Manus：Plan（可选）+ reason ⇄ tools + summarize
- 工具：读/写/shell/检索/terminate；默认工作区 `artifacts/agent_workspace`
- SSE：节点事件 + summarize token；`/stream` 续聊 thread
- HITL：写文件/shell 审批（interrupt + resume）
- 评测：`python -m evals.ca7.run_ca7`（离线 + 真模型题）

### 说明

- 需本机隧道 Qwen `18000`、bge `18001` 做真联调
- 产品壳暂用 `/stream`；UI 优化见待办 FE-OPT
