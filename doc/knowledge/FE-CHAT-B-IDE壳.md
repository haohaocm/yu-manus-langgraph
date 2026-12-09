# FE-CHAT-B：IDE 壳

**入口：** 仍为 `http://127.0.0.1:8200/`（对话 + 右栏工作区）  
**对标：** Cursor / Devin「左聊右码」  
**明天学：** LEARN-CODELOOP（写项目闭环口述）

## 布局

| 区域 | 作用 |
|------|------|
| 左 | 会话列表 |
| 中 | DSH 对话（用户右 / AI 左 / 思考折叠） |
| 右 | 文件树 + Monaco（CDN；失败降级 textarea） |
| 底 | 命令输出面板（聚合 SSE 中 shell/工具摘要） |

## API

- `GET /workspace/tree?path=` — 列目录（JSON）  
- `GET /workspace/file?path=` — 读文本  
- `PUT /workspace/file` — 根内保存（UTF-8）  
出逃 → 403。与 Agent 工具同一 `WORKSPACE_ROOT`。

## 联动

- HITL / 过程中的 path 可点开到编辑器  
- `run_shell` 等结果进底栏输出面板  

计划：[`../development/plans/2026-12-09-FE-CHAT-B-IDE壳.md`](../development/plans/2026-12-09-FE-CHAT-B-IDE壳.md)
