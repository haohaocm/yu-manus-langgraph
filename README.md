# yu-manus-langgraph

用 **LangGraph** 实现的 Cursor 类 Agent（YuManus 路线）：可检索、可改文件、可跑命令、可计划、可断点、可 SSE、可 HITL、可固定题评测。

**版本：** `1.12.7`  
**完成情况：** [`doc/development/平台完成情况-v1.12.7.md`](doc/development/平台完成情况-v1.12.7.md)  
**每日待办：** [`doc/development/待办清单.md`](doc/development/待办清单.md)  
**启动清单：** [`doc/development/项目启动清单.md`](doc/development/项目启动清单.md)  
**变更：** [`CHANGELOG.md`](CHANGELOG.md)

## 功能一览（1.12.7）

| 能力 | 说明 |
|------|------|
| Agent 图 | rewrite → plan_clf → Plan（可选）→ reason ⇄ tools → summarize → persist_run |
| 写/改文件 | 沙箱内 `write_file` / `str_replace`（默认工作区 `artifacts/agent_workspace`） |
| Shell | 受控 `run_shell` |
| 检索 | hybrid + `semantic_search`；Explore 只读子代理 |
| 流式 | SSE 节点事件 + summarize token；`/stream` 续聊 / Stop / 组句 |
| HITL | 写文件/shell/MCP 审批；续跑复用 `run_id` |
| 记忆 | 短期 / 会话晋升 / 运行日志；三类门面 |
| **CRED** | 检索命中规则可信度；tools 统一 `evaluate_tool_evidence` |
| **ERR-1** | 工具契约失败摘要回喂 reason（`[tool_failed]`） |
| 取消 | `/agent/cancel`；取消轮不进表面历史 |
| 评测 | `python -m evals.ca7.run_ca7` |

**产品壳：** 暂用 `/stream`；CA-8 仍⏸。

## 快速开始

```powershell
cd yu-manus-langgraph
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # 按需改 OPENAI_BASE_URL / WORKSPACE_ROOT / HITL_ENABLED
```

真联调需隧道：

| 服务 | 本机 | 用途 |
|------|------|------|
| Qwen（vLLM） | `127.0.0.1:18000` | 对话 |
| bge-m3 | `127.0.0.1:18001` | embedding / 检索 |

```powershell
.\scripts\ensure_env.ps1          # 检测；缺服务可 -StartMissing
python -m app.main                # http://127.0.0.1:8200
```

| 页面 | URL |
|------|-----|
| 试玩流式 | http://127.0.0.1:8200/stream |
| 健康检查 | http://127.0.0.1:8200/health |

测后可关环境：`.\scripts\stop_env.ps1 -AlsoApp`

## 文档导航

| 文档 | 说明 |
|------|------|
| [`CHANGELOG.md`](CHANGELOG.md) | 版本变更 |
| [`doc/knowledge/`](doc/knowledge/) | 能力落地与学习提纲 |
| [`doc/knowledge/reason节点执行流程.md`](doc/knowledge/reason节点执行流程.md) | reason / next_prompt 流程图 |
| [`doc/development/待办清单.md`](doc/development/待办清单.md) | 每日待办 |

## License

见仓库根目录许可声明（若有）。
