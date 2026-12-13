# CHUNK-ROUTE CR-0（2026-12-13 晚）

**状态：** ✅  
**计划：** [`../development/plans/2026-12-13-CHUNK-ROUTE-切块分流完善.md`](../development/plans/2026-12-13-CHUNK-ROUTE-切块分流完善.md)

## 产出

| 项 | 路径 |
|----|------|
| 口径知识 | `doc/knowledge/CHUNK-ROUTE-切块分流.md` |
| 常量 | `app/search/chunk_route.py`（策略/mode/后缀表） |
| 单测 | `tests/test_chunk_route_cr0.py` |

## 拍板摘要

- `line` 默认全行窗；`ast` 兼容旧义；`auto` 按后缀表（CR-1+ 才接入）  
- `.py` → python_ast；`.md`/`.mdx` → markdown_header；其它 → line  

**未做：** 未改 `chunk_file` 行为。

## 下一刀

**做 CR-1**
