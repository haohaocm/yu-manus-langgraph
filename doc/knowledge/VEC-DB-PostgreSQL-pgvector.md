# VEC-DB：PostgreSQL + pgvector

**计划：** [`../development/plans/2026-12-14-VEC-DB-P0-外置向量库选型.md`](../development/plans/2026-12-14-VEC-DB-P0-外置向量库选型.md)  
**记录：** [P0 探活](../records/2026-12-14-VEC-DB-P0-探活.md) · [V1](../records/2026-12-14-VEC-DB-V1.md) · [V2](../records/2026-12-14-VEC-DB-V2.md) · [V3](../records/2026-12-14-VEC-DB-V3.md) · [V4+V5](../records/2026-12-14-VEC-DB-V4-V5.md)  
**进度：** **V0–V5 ✅ 主线收口**

## 1. 选定

- 外置向量：**虚拟机 Postgres + pgvector**（库 **`manus_vec`**，表 **`code_chunks`**）  
- 维数 **1024**（bge-m3）；HNSW + cosine  
- **BM25 仍本机**；向量写/读可走 PG；Python 侧 hybrid 加权融合  
- **默认 `SEARCH_VECTOR_BACKEND=json`**（本地 `vectors.json`）；显式 `pgvector` 才切外置库  

## 2. 和现有库的关系

| 对象 | 态度 |
|------|------|
| `yu_ai_agent.vector_store` | 只参照维数/HNSW；**不复用** |
| `rwdb` | RealWorld 业务库；**不塞代码向量** |
| 本地 JSON | 默认路径；可与 PG 双轨 |

## 3. 配置

| 变量 | 默认 | 含义 |
|------|------|------|
| `SEARCH_VECTOR_BACKEND` | `json` | `json` \| `pgvector` |
| `VEC_DB_URL` | 空 | `postgresql://…@192.168.17.128:5432/manus_vec`（pgvector 时必填） |
| `VEC_DB_DIM` | `1024` | 须与表 `vector(N)` 一致 |

启用外置库示例见 `.env.example`。虚拟机须开、Docker Postgres 须在跑；`192.168.17.128` 建议直连不走代理。

## 4. 代码地图

| 路径 | 职责 |
|------|------|
| `sql/manus_vec_v1.sql` | DDL |
| `app/search/pgvector_store.py` | 连接 / upsert / delete / search / 全量与 path 同步 |
| `app/search/hybrid.py` · `search_hybrid` | 读：向量分可来自 PG |
| `app/search/incremental.py` · `refresh_hybrid_for_paths` | 写：脏 path 删旧+upsert（V4） |
| `app/tools/search_tools.py` | 全量 rebuild 时全表 sync；增量靠 refresh |

## 5. 行为摘要

| 场景 | json | pgvector |
|------|------|----------|
| 向量相似度 | 内存 cosine | PG top 池回填分 |
| BM25 | 本机 | 本机 |
| 全量建索引 | 只 JSON | JSON + 全表 replace PG |
| 写文件后增量 | 内存/JSON IDX-INC | 另对脏 path：`delete_by_paths` + upsert |
| shell 绕过写工具改盘 | 仍可不追踪 | 同左；可用 `rebuild=true` |

## 6. 自测

```powershell
# 不连库
.\.venv\Scripts\python.exe -m pytest tests/test_pgvector_store_v2.py tests/test_hybrid_pgvector_v3.py tests/test_pgvector_inc_v4.py -q

# 连 VM（需 VEC_DB_URL）
$env:VEC_DB_URL="postgresql://postgres:***@192.168.17.128:5432/manus_vec"
.\.venv\Scripts\python.exe -m pytest tests/test_pgvector_store_v2.py tests/test_hybrid_pgvector_v3.py tests/test_pgvector_inc_v4.py -q
```

## 7. 切片状态

| ID | 状态 |
|----|------|
| V0 探活 | ✅ |
| V1 建库建表 | ✅ |
| V2 写入适配 | ✅ |
| V3 hybrid 读路径 | ✅ |
| V4 IDX-INC 写 PG | ✅ |
| V5 文档/默认策略 | ✅（默认仍 json） |
| VEC dogfood | ✅ 真 bge+VM；见 [记录](../records/2026-12-14-VEC-DOGFOOD.md) |
