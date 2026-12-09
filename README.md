# yu-manus-langgraph

用 **LangGraph** 实现的 Cursor / DSH 类编码 Agent（YuManus 路线）：可检索、可改文件、可跑命令、可计划、可断点、可 SSE、可 HITL、可对话壳前端、可固定题评测。

**版本：** `1.12.9`  
**完成情况：** [`doc/development/平台完成情况-v1.12.9.md`](doc/development/平台完成情况-v1.12.9.md)  
**前端使用与启动：** [`doc/knowledge/对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md)  
**每日待办：** [`doc/development/待办清单.md`](doc/development/待办清单.md)  
**启动清单：** [`doc/development/项目启动清单.md`](doc/development/项目启动清单.md)  
**变更：** [`CHANGELOG.md`](CHANGELOG.md)

## 功能一览（1.12.9）

| 能力 | 说明 |
|------|------|
| Agent 图 | rewrite → plan_clf → Plan（可选）→ reason ⇄ tools → summarize → persist_run |
| 写/改文件 | 沙箱内 `write_file` / `str_replace`；默认可写区 `artifacts/agent_workspace` |
| Shell | 受控 `run_shell`；**工作根内 cwd 默认可信任免批** |
| 检索 | hybrid + `semantic_search`；写后增量索引；Explore 只读子代理 |
| **对话壳** | 主入口 `/`：DSH 布局（用户右 / AI 左 / 思考折叠）+ HITL 内联 + Stop |
| 流式 API | `GET /agent/stream`；HITL ` /agent/hitl/resume`；`/agent/cancel` |
| HITL | 写/shell/MCP 审批；根内写信任 + 根内 shell 信任（可关） |
| 记忆 / CRED / ERR-1 | 短期·会话·运行日志；检索可信度；工具失败回喂 |
| 评测 | CA-7；`evals/algo/` 算法题库 |

**后置：** IDE 壳（文件树 / 编辑器 / 终端）→ **FE-CHAT-B**。旧试玩页 `/stream` 仍可用。

## 快速开始

```powershell
cd yu-manus-langgraph
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # 按需改 OPENAI_BASE_URL / WORKSPACE_ROOT / HITL_*
```

### 只看前端 UI

```powershell
python -m app.main
# 浏览器 → http://127.0.0.1:8200/
```

### 真联调（需 Qwen + bge 隧道）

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
| **对话壳（主入口）** | http://127.0.0.1:8200/ |
| 旧 SSE 试玩 | http://127.0.0.1:8200/stream |
| OpenAPI | http://127.0.0.1:8200/docs |
| 健康检查 | http://127.0.0.1:8200/health |

测后可关环境：`.\scripts\stop_env.ps1 -AlsoApp`

更细的前端操作（侧栏、思考折叠、HITL、Stop）见：  
[`doc/knowledge/对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md)

## 本版相对 1.12.8 做了什么

- **FE-CHAT-A / FE-STATIC**：静态对话壳，主入口从调试页升级为产品向聊天 UI  
- **FE-DSH-UI**：按 DSH 模板重排（右用户 / 左 AI / 思考小字折叠 / 浅色 Composer）  
- **HITL-SHELL-TRUST**：工作根内 shell 信任免批  
- **DOGFOOD-ALGO / LIVE-MCP**：实战与烟测记录收口  

## 文档导航

| 文档 | 说明 |
|------|------|
| [`CHANGELOG.md`](CHANGELOG.md) | 版本变更 |
| [`doc/knowledge/对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md) | 前端使用与启动 |
| [`doc/knowledge/FE-CHAT-A-对话壳.md`](doc/knowledge/FE-CHAT-A-对话壳.md) | 对话壳能力 |
| [`doc/knowledge/用本Agent开发真实项目.md`](doc/knowledge/用本Agent开发真实项目.md) | 指到真工程 |
| [`doc/development/待办清单.md`](doc/development/待办清单.md) | 每日待办 |

## License

见仓库根目录许可声明（若有）。
