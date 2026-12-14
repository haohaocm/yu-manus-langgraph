# IDX-INC：写后增量更新检索索引

**计划：** [`../development/plans/2026-12-08-IDX-INC-增量索引.md`](../development/plans/2026-12-08-IDX-INC-增量索引.md)（**P0–P4 ✅ 收口**）  
**承接：** 已完成的 [IDX-WS 全仓索引](../records/2026-11-24-IDX-WS-全仓索引.md)

## 1. 要解决什么

Agent 用 `write_file` / `str_replace` 改了工作区文件后，若仍用**旧的** hybrid 索引做 `semantic_search`，会命中**过期摘录**（文件已新、检索仍旧）。

全量 `rebuild=true` / `python -m app.search.reindex` 能修，但慢、易忘。IDX-INC 让「刚改过的路径」自动进索引，写项目中途检索保持新鲜。

## 2. 本仓「向量库」指什么

口语里的向量库，在这里是：

- 内存：`HybridIndex` = 同一批 `chunks` 上的 **BM25 + embedding 向量**
- 落盘：`chunks.json` + `vectors.json`（+ manifest）

**不是** Chroma / Milvus 等外置库（那是待办 **VEC-DB**）。

## 3. 「增量」怎么做（MVP 口径）

| 说法 | 本步是否采用 |
|------|----------------|
| 只更新**被改那几行**的向量 | ❌ 不做（行窗切块下，一行会影响多块；复杂度高） |
| 对**脏文件整文件**重切块 → 重 embed → **替换该 path 在索引里的全部块** | ✅ MVP |
| 未改文件的向量尽量复用 | ✅ |
| BM25 | 与 chunks 对齐；实践上对整表重建（相对 embed 通常更便宜） |

**脏路径（dirty path）：** 写盘成功后登记「这个相对路径过期了」；检索时取出脏列表，只刷新这些 path。

## 4. 写工具 vs 更新索引（挂接）

| 位置 | 行为 |
|------|------|
| `write_text_safe` / `str_replace_safe` | 成功 → `mark_dirty(rel_path)`（`SEARCH_INCREMENTAL=true`） |
| `get_or_build_hybrid_index` | 缓存命中且有脏 → `take_dirty` + `refresh_hybrid_for_paths`；全量 rebuild 时清空脏集 |
| 算法 | `app/search/incremental.py` · `refresh_hybrid_for_paths` |

`run_shell` 等绕过写工具改盘的路径，MVP **不追踪**；可用 `rebuild=true` 或后续加搜前 mtime。

## 5. 非目标

| ID | 区别 |
|----|------|
| **VEC-DB** | 已收口：PG+pgvector；脏 path 同步见 `maybe_sync_dirty_paths_to_pg`（[VEC-DB 知识页](VEC-DB-PostgreSQL-pgvector.md)） |
| **CHUNK-AST** | 按函数/类切块（已收口，见 [CHUNK-AST-结构切块.md](CHUNK-AST-结构切块.md)）；不是增量刷新本身 |
| **IDX-WS** | 已完成：全仓可扫可建；IDX-INC 是写后增量维护 |

## 6. 开关

| 变量 | 默认 | 含义 |
|------|------|------|
| `SEARCH_INCREMENTAL` | true | 写后打脏标 + 搜时懒刷新 |
| `SEARCH_INC_PERSIST` | true | 增量后落盘 `chunks`/`vectors` |

回滚：两开关 false / 或继续 `rebuild=true`。

## 7. 代码地图

| 路径 | 职责 |
|------|------|
| `app/search/incremental.py` | dirty set + `refresh_hybrid_for_paths` |
| `app/tools/fs_write.py` | 写成功 `mark_dirty` |
| `app/tools/search_tools.py` | 懒刷新缓存 |
| `tests/test_search_incremental_*.py` | dirty / refresh / wire |

## 8. 进度

| 步 | 状态 |
|----|------|
| P0 本文 | ✅ |
| P1 脏路径登记 | ✅ |
| P2 按 path 刷新 | ✅ |
| P3 挂写工具 + 搜入口 | ✅ |
| P4 文档/开关收口 | ✅ |
