# CHUNK-ROUTE：按类型分流切块

**计划：** [`../development/plans/2026-12-13-CHUNK-ROUTE-切块分流完善.md`](../development/plans/2026-12-13-CHUNK-ROUTE-切块分流完善.md)  
**进度：** **CR-0～CR-3 ✅ 收口**  
**承接：** [CHUNK-AST-结构切块.md](CHUNK-AST-结构切块.md)

## 1. 概念

| 词 | 含义 |
|----|------|
| **路由（route）** | 根据「全局 mode + **文件路径后缀**」选出**策略 id**（不读正文、不分类用户对话） |
| **策略（strategy）** | 具体切法：`line` / `python_ast` / `markdown_header` |
| **与 hybrid** | 无关；只决定**索引文件**怎么切块 |
| **用户聊天输入** | **不走** CHUNK-ROUTE；见 TOK-1 / 投影 |

## 2. `SEARCH_CHUNK_MODE`

| 值 | 行为 |
|----|------|
| `line`（**默认**） | 所有文件走行窗 |
| `ast` | 兼容旧义：仅 `.py` → AST，其它 → line |
| `auto` | 按后缀表：`.py`→AST；`.md`/`.mdx`→标题切；其它→line |

改 mode 后须**重建索引**（或 IDX-INC 脏刷新）才影响检索。

## 3. 代码地图

| 路径 | 职责 |
|------|------|
| `app/search/chunk_route.py` | 路由表、`resolve_chunk_strategy`、`chunk_text_by_strategy` |
| `app/search/chunk_markdown.py` | `chunk_markdown_headers`（H1～H3；围栏内 `#` 忽略） |
| `app/search/chunk_ast.py` | Python AST |
| `app/search/chunking.py` · `chunk_file` | 读盘后走路由 |
| `tests/test_chunk_route*.py` / `test_chunk_markdown.py` | 单测 |

## 4. 自测（不依赖 bge）

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_chunk_route_cr0.py tests/test_chunk_route.py tests/test_chunk_markdown.py tests/test_chunk_file_mode.py -q
```

## 5. 非本主题

- VEC-DB；全语言 tree-sitter；用户消息分类切块
