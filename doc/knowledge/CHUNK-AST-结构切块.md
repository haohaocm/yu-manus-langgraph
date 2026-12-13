# CHUNK-AST：按语法结构切 Python 源码

**计划：** [`../development/plans/2026-12-13-CHUNK-AST-结构切块.md`](../development/plans/2026-12-13-CHUNK-AST-结构切块.md)（**步骤 0～3 ✅ 收口**）  
**记录：** [步骤1](../records/2026-12-13-CHUNK-AST-步骤1.md) · [步骤2](../records/2026-12-13-CHUNK-AST-步骤2.md) · [步骤3](../records/2026-12-13-CHUNK-AST-步骤3.md)

## 1. 要解决什么

旧切块是**固定行窗**（默认约 40 行 + overlap）：把文件当纯文本按行切开。  
一个很长的函数会被拦腰切成两块，检索/进模容易「只命中半截」。

CHUNK-AST 在 **Python（MVP）** 上按 **顶层函数 / 类** 等语法单元切块，再交给现有 hybrid（混合检索）索引链路。

## 2. 两种切法对照

| | 行窗 `line`（默认） | 结构 `ast` |
|--|--|--|
| 依据 | 固定行数滑动窗口 | Python AST：顶层 `def` / `async def` / `class` |
| 典型问题 | 大函数被切断 | 极长单函数仍可能很大（本步不拆方法） |
| 其它后缀（`.md` 等） | 行窗 | 仍走行窗（只有 `.py` 走 AST） |
| 解析失败 | — | 回退行窗 |

**口语：** 旧 = 按「文本行」切；新 = 按「代码结构」切（再进检索）。

## 3. 怎么打开

| 变量 | 默认 | 含义 |
|------|------|------|
| `SEARCH_CHUNK_MODE` | `line` | `line` \| `ast` |
| `SEARCH_CHUNK_LINES` / `OVERLAP` | 40 / 10 | 行窗参数；AST 失败回退时也用 |

改 mode 后须**重建索引**（或依赖 IDX-INC 脏路径整文件重切）才影响 `semantic_search`。仅改配置、不重建，磁盘上仍是旧切法产物。

## 4. 代码地图

| 路径 | 职责 |
|------|------|
| `app/search/chunk_ast.py` | `chunk_python_ast` / `chunk_python_ast_file` |
| `app/search/chunking.py` | `chunk_file` 读 mode；`split_line_windows` |
| `app/config.py` | `search_chunk_mode` |
| `app/search/incremental.py` | 增量刷新同样传 mode |
| `tests/test_chunk_ast.py` | 结构边界 / 回退 |
| `tests/test_chunk_file_mode.py` | 接入 `chunk_file` / workspace |
| `tests/fixtures/chunk_ast/` | 大结构夹具 |

## 5. 与相邻能力的边界

| ID | 区别 |
|----|------|
| **IDX-INC** | 写后按脏 path **刷新**索引；切块算法仍由 `SEARCH_CHUNK_MODE` 决定 |
| **IDX-WS** | 全仓可扫可建；不规定切法 |
| **TOK-1** | 对话进模 token 上限；**不是**文件切块（CHUNK-AST 收口后再开） |
| **VEC-DB** | 外置向量库产品；本步不换 |
| **CHUNK-ROUTE** | 按后缀选策略（line/ast/auto）；见 [CHUNK-ROUTE-切块分流.md](CHUNK-ROUTE-切块分流.md) |

## 6. 验收自测（不依赖 bge）

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_chunk_ast.py tests/test_chunk_file_mode.py -q
```

期望：全部 passed。
