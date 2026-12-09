# FE-CHAT-A：对话壳（阶段 A）

**入口：** `http://127.0.0.1:8200/` 或 `/chat`  
**静态目录：** `app/static/chat/`  
**对标：** DSH 对话布局（用户右 / AI 左 / 思考小字折叠）+ Cursor 能力集  
**视觉迭代：** **FE-DSH-UI**（浅色主区；[计划](../development/plans/2026-12-09-FE-DSH-UI.md)）  
**阶段 B：** [FE-CHAT-B-IDE壳.md](FE-CHAT-B-IDE壳.md)（文件树 / Monaco / 命令输出）已落地

## 布局

| 区域 | 作用 |
|------|------|
| 左栏 | 会话列表（localStorage）、新建对话 |
| 主栏 | **用户靠右**浅蓝气泡；**AI 靠左**正文；其上为 `details.think` 小字过程（完成后 `collapseThink`） |
| HITL | 内联在本轮 AI 列下方 |
| 底栏 Composer | 大圆角白卡；Enter 发送、Shift+Enter 换行、Stop |
| 开发者抽屉 | 原始 SSE（默认关） |

## API（未改协议）

- `GET /agent/stream` — 开跑
- `GET /agent/hitl/resume` — 批准/拒绝后续流
- `GET|POST /agent/cancel` — Stop
- `GET /agent/threads/{id}` — 状态
- `GET /agent/tasks` — 可选任务名片

## 旧页

- `/stream`：原 FE-OPT 日志向试玩页  
- `/legacy-run`：原 `/` 非流式表单  

## 手测建议

1. `python -m app.main` → 打开 `/`
2. 示例「摸一下目录」→ 见用户泡 + 过程卡 + 助手答复
3. 触发 MCP/写盘审批 → HITL 卡批准后续流
4. Stop 中断；「+」新建会话；侧栏切换 thread 续聊

## 计划 / 记录

- [`../development/plans/2026-12-09-FE-CHAT-A-对话壳.md`](../development/plans/2026-12-09-FE-CHAT-A-对话壳.md)
- [`../records/2026-12-09-FE-CHAT-A-对话壳.md`](../records/2026-12-09-FE-CHAT-A-对话壳.md)
