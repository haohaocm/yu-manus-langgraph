# CHUNK-ROUTE：按类型分流切块（2026-12-13）

> **状态：** **CR-0～CR-3 ✅ 收口**。  
> **承接：** [CHUNK-AST](2026-12-13-CHUNK-AST-结构切块.md)（Python AST MVP + `SEARCH_CHUNK_MODE=line|ast`）。  
> **后置：** VEC-DB（换外置向量库）不在本主题。

## 1. 背景与目标

### 要解决什么

现在切块只有两档：

- 默认：**行窗**（按固定行数切任意文本）  
- 可选：`SEARCH_CHUNK_MODE=ast` 时 **仅 `.py`** 走 AST  

缺少「看文件类型再选切法」的统一分流。Markdown、其它语言、纯文本都挤在行窗上，大标题文档/多语言仓检索容易碎或不准。

### 目标（做完后系统能怎样）

- **`chunk_file` 仍是统一入口**：读盘 → **路由选策略** → 产出同样的 `TextChunk`  
- 策略可扩展：至少 **line / python_ast / markdown_header**；未知类型回退 line  
- 配置语义清晰：全局开关与「按后缀路由」不打架  
- 默认可回退、不突变既有索引行为  

### 非目标

| 不做 | 原因 |
|------|------|
| 全语言完备 AST / tree-sitter 全家桶 | 过大；本主题先分流骨架 + 1～2 策略 |
| Unstructured / PDF OCR 管道 | 另题 |
| **VEC-DB** | 换存储底座，后置 |
| 改 BM25/embedding 算法本身 | 只改「怎么切成块」 |

## 2. 现状

| 模块 | 行为 |
|------|------|
| `app/search/chunking.py` · `chunk_file` | `mode=ast` 且 `.py` → `chunk_python_ast`；否则行窗 |
| `app/search/chunk_ast.py` | Python 顶层 def/class |
| `Settings.search_chunk_mode` | `line` \| `ast` |
| IDX-INC / workspace | 经 `chunk_file`，已吃 mode |

**缺口：** 无独立「类型 → 策略」表；无 Markdown 等策略；`ast` 名容易让人以为「全局结构切」，实际只对 `.py`。

## 3. 步骤表（CR-0～CR-3）

### CR-0 — 口径与类型表（文档 + 配置草案，可少许常量）

| | |
|--|--|
| **做什么** | 定策略名、后缀映射、与现有 `SEARCH_CHUNK_MODE` 的兼容关系；落计划/短知识草稿 |
| **工作目标** | **能力：** 编码前全员对「谁覆盖谁」无歧义。**概念：** *路由（route）* = 选策略；*策略（strategy）* = 具体切法；与检索 hybrid 无关。**I/O：** 表：`后缀 → 策略 id`；配置项草案（见下）。**边界：** 本步可不改 `chunk_file` 行为。**交给：** CR-1 |
| **如何测试** | 文档表自洽；与 CHUNK-AST 知识页交叉引用无矛盾 |

**建议配置口径（拍板用）：**

| 变量 | 建议 | 含义 |
|------|------|------|
| `SEARCH_CHUNK_MODE` | 保留 | `line` = 全员行窗（兼容旧）；`auto`（新）= 按后缀路由；`ast` = 兼容旧义：`.py` 用 AST，其它行窗 |
| （可选）`SEARCH_CHUNK_ROUTE` | 后置 | 覆盖默认后缀表的 JSON/逗号规则 |

**默认路由表（CR-0 定稿，CR-1 落代码）：**

| 后缀 | 策略 |
|------|------|
| `.py` | `python_ast`（失败 → `line`） |
| `.md` / `.mdx` | `markdown_header`（失败 → `line`） |
| 其它文本 | `line` |

### CR-1 — 分流器纯函数

| | |
|--|--|
| **做什么** | `resolve_chunk_strategy(path, mode) -> strategy_id`；`chunk_text_by_strategy(...)` 骨架；单测多后缀 |
| **工作目标** | **能力：** 给定路径+mode 稳定选出策略，不读磁盘也可测。**概念：** 分流与切分分离，便于单测。**I/O：** 入参 rel_path/mode；出参策略名；未知 → `line`。**边界：** Markdown 可先 stub 走行窗。**依赖：** CR-0。**交给：** CR-2 |
| **如何测试** | `tests/test_chunk_route.py`：`.py`+auto→python_ast；`.md`+auto→markdown_header；`mode=line` 强制全 line；非法后缀 → line |

### CR-2 — Markdown 策略落地（+ 可选第二策略）

| | |
|--|--|
| **做什么** | `chunk_markdown_headers(text) -> list[TextChunk]`：按 AT1～H3（或 AT1～H2）标题切；无标题则回退行窗 |
| **工作目标** | **能力：** README/设计文档按节检索。**概念：** 标题边界 ≈ 文档「段落结构」。**I/O：** 同 `TextChunk`；chunk_id 可含 `md-h`。**边界：** 不解析 HTML；不处理前端框架 MDX 组件。**依赖：** CR-1。**交给：** CR-3 |
| **如何测试** | 夹具 `tests/fixtures/chunk_route/sample.md`：两节标题各成块、标记串同块；无标题文件 = 行窗 |

### CR-3 — 接入 `chunk_file` + 文档收口

| | |
|--|--|
| **做什么** | `chunk_file` / workspace / 增量走路由；`.env.example`；知识页；待办归档 |
| **工作目标** | **能力：** `SEARCH_CHUNK_MODE=auto` 重建索引后检索吃到分流结果；默认 `line` 行为不变。**概念：** 改 mode 须重建或脏刷新。**边界：** 不强制改用户 `.env` 默认。**依赖：** CR-2。**交给：** 收口 |
| **如何测试** | 扩展 `test_chunk_file_mode`；`mode=line` 回归绿；`auto` 下 py/md 策略不同；知识页与 CHUNK-AST 边界写清 |

## 4. 涉及文件（预计）

| 路径 | 动作 |
|------|------|
| `app/search/chunk_route.py`（新） | 路由表 + `resolve_chunk_strategy` |
| `app/search/chunk_markdown.py`（新） | Markdown 标题切块 |
| `app/search/chunking.py` | `chunk_file` 接路由 |
| `app/config.py` / `.env.example` | `auto` 模式说明 |
| `tests/test_chunk_route.py` 等 | 单测 + 夹具 |
| `doc/knowledge/CHUNK-ROUTE-*.md` | 知识页 |
| 兼容 | 保留 `chunk_ast.py`；`mode=ast` 语义不变 |

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 默认改 `auto` 导致索引块形态突变 | **默认仍 `line`**；`auto` 显式开启 |
| Markdown 误切（代码围栏内 `#`） | MVP 可简单规则；围栏感知作 CR-2 加分项或后置 |
| 与 `mode=ast` 命名混淆 | CR-0 文档写清；知识页对照表 |

回滚：`SEARCH_CHUNK_MODE=line` + 重建索引。

## 6. 验收清单

- [x] CR-0：类型表与 mode 兼容口径确认（知识页 + `chunk_route.py` 常量）  
- [x] CR-1：分流器单测绿（`resolve_chunk_strategy`）  
- [x] CR-2：Markdown 策略 + 夹具绿  
- [x] CR-3：接入 `chunk_file`；默认 line；知识页收口  

## 7. 收口

CHUNK-ROUTE 主线完成。默认仍 `SEARCH_CHUNK_MODE=line`；要用分流设 `auto` 并重建索引。
