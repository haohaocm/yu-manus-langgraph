# yu-manus-langgraph

用 **LangGraph** 实现的 Cursor / DSH 类编码 Agent（YuManus 路线）：可检索、可改文件、可跑命令、可计划、可断点、可 SSE、可 HITL、可对话壳前端、可固定题评测。

**版本：** `1.12.10`  
**完成情况：** [`doc/development/平台完成情况-v1.12.10.md`](doc/development/平台完成情况-v1.12.10.md)  
**前端使用与启动：** [`doc/knowledge/对话壳前端使用与启动.md`](doc/knowledge/对话壳前端使用与启动.md)  
**每日待办：** [`doc/development/待办清单.md`](doc/development/待办清单.md)  
**启动清单：** [`doc/development/项目启动清单.md`](doc/development/项目启动清单.md)  
**变更：** [`CHANGELOG.md`](CHANGELOG.md)

## 功能一览（1.12.10）

| 能力 | 说明 |
|------|------|
| Agent 图 | rewrite → plan_clf → Plan（可选）→ reason ⇄ tools → summarize → persist_run |
| 写/改文件 | 沙箱内 `write_file` / `str_replace`；默认可写区 `artifacts/agent_workspace` |
| Shell | 受控 `run_shell`；工作根信任；**一键受控 shell**（对话壳底栏） |
| 检索 | hybrid + 增量索引；**AST / 按后缀分流切块**（`SEARCH_CHUNK_MODE`） |
| 进模上下文 | 近窗投影 + **TOK-1 进模 token 硬帽**（reason/summarize；默认关） |
| **对话壳 / IDE** | `/`：DSH + 文件树/Monaco/命令输出（FE-CHAT-B） |
| 流式 API | `GET /agent/stream`；HITL resume；cancel |
| 评测 | CA-7；`evals/algo/` + `judge_file` |

**后置：** VEC-DB（外置向量库）。旧试玩页 `/stream` 仍可用。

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

## 本版相对 1.12.9 做了什么

- **CHUNK-AST / CHUNK-ROUTE**：Python 结构切块 + `line|ast|auto` 后缀分流（含 Markdown 标题切）  
- **TOK-1 / TOK-1-SUM**：进模 token 预算裁剪（reason + summarize）  
- **FE-CHAT-B4b**：一键受控 shell  
- **自测**：RealWorld / Agent-RW / TOK-1 启用烟测收口  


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
