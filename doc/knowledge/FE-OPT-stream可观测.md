# FE-OPT：`/stream` 可观测（本仓库）

> 状态：**完成**（2026-12-01）  
> 计划：[`../development/plans/2026-12-01-FE-OPT-stream前端可观测.md`](../development/plans/2026-12-01-FE-OPT-stream前端可观测.md)

## 做了什么

- 页头**会话状态条**：续聊中 / 新对话 + thread  
- 事件流中文卡片：**提问整理**（query_rewrite）、**是否规划**（plan_clf）  
- HITL 分区：工具、路径/命令、**MCP 目标**、风险、可滚动预览  
- 未改后端图语义；未做 CA-8 壳  

## 怎么看

打开 `http://127.0.0.1:8200/stream`（端口以配置为准），跑一条任务，在「事件流」里找紫色/青色卡片。

## 单测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_fe_opt_stream_html.py -q
```
