# DOGFOOD-AUTO-INDEX（2026-12-14）

**目标：** `SEARCH_CHUNK_MODE=auto` + 重建索引后，semantic / hybrid 命中是否更贴 **函数块** / **Markdown 标题块**。  
**结论：** ✅ 通过。

## 环境

| 项 | 结果 |
|----|------|
| `ensure_env -StartMissing` | 实验室启 Qwen + bge；本机隧道 `:18000`/`:18001` OK |
| 本应用 `:8200` | 已启 |
| MCP `mcp-java` `:8090` | `/ping` ok（`.env` 中 `MCP_ENABLED=true`） |
| `.env` | 写入 `SEARCH_CHUNK_MODE=auto`（原先缺省 → 默认 line） |

## 语料工作区

`artifacts/dogfood_auto_index/`：

- `large_structured.py`（CHUNK-AST 夹具）
- `sample.md`（CHUNK-ROUTE 标题夹具）

路由自检（进程读 settings）：

| 路径 | 策略 |
|------|------|
| `large_structured.py` | `python_ast` |
| `sample.md` | `markdown_header` |
| `notes.txt`（虚拟） | `line` |

## 烟测（`POST /api/embed-compare`，`rebuild=true` 一次）

- **chunk_count：** 78  
- **backend：** `http:bge-m3`，dim=1024  

### 查询 A（Python 函数）

`feature_alpha_001 CHUNKAST_MARKER_001 structured fixture function`

| rank | path | 观感 |
|------|------|------|
| 1 | `large_structured.py:12-29` | **整函数** `feature_alpha_001`（含 docstring/marker），hybrid≈0.997 |

### 查询 B（Markdown 标题）

`Section Alpha CHUNKROUTE_MD_ALPHA markdown heading`

| rank | path | 观感 |
|------|------|------|
| 1 | `sample.md:5-10` | **`## Section Alpha` 整段**（含 ALPHA marker），hybrid=1.0 |
| 2–3 | `sample.md` Beta / Gamma 标题块 | 标题边界清晰 |

## 备注

- CLI 直接 `from app.tools.search_tools import semantic_search` 会因 explore 循环 import 失败；本轮以 **同 hybrid 路径的 `/api/embed-compare`** 验收（与工具共用索引构建）。  
- 测后按惯例 `stop_env -AlsoApp`；MCP 进程需另停（不在 `stop_env` 内）。
